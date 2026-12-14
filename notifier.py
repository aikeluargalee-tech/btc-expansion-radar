"""Native Windows audible alarms (synthesized WAV + winsound) and Toast notifications."""
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import struct
import subprocess
import wave

try:
    import winsound
except ImportError:  # pragma: no cover - non-Windows test environment
    winsound = None

MYT = timezone(timedelta(hours=8))
SAMPLE_RATE = 44100
DEFAULT_SOUND_DIR = (
    Path(os.environ.get("LOCALAPPDATA", ".")) / "BTCExpansionRadarV1" / "sounds"
)
TOAST_APP_ID = (
    r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
)

_POWERSHELL_TOAST_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$title = [System.Security.SecurityElement]::Escape($env:RADAR_TOAST_TITLE)
$body = [System.Security.SecurityElement]::Escape($env:RADAR_TOAST_BODY)
$scenario = $env:RADAR_TOAST_SCENARIO
if ($scenario -notin @('default', 'alarm', 'reminder')) { $scenario = 'default' }
try {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $xmlStr = "<toast scenario='$scenario'><visual><binding template='ToastGeneric'><text>$title</text><text>$body</text></binding></visual><audio silent='true'/></toast>"
    $doc = New-Object Windows.Data.Xml.Dom.XmlDocument
    $doc.LoadXml($xmlStr)
    $toast = New-Object Windows.UI.Notifications.ToastNotification $doc
    $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:RADAR_APP_ID)
    $notifier.Show($toast)
    Write-Output 'TOAST_OK'
} catch {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $icon = New-Object System.Windows.Forms.NotifyIcon
    $icon.Icon = [System.Drawing.SystemIcons]::Warning
    $icon.Visible = $true
    $icon.ShowBalloonTip(7000, $env:RADAR_TOAST_TITLE, $env:RADAR_TOAST_BODY, [System.Windows.Forms.ToolTipIcon]::Warning)
    Start-Sleep -Milliseconds 3500
    $icon.Dispose()
    Write-Output 'BALLOON_OK'
}
"""


def xml_escape(text: str) -> str:
    """Escape XML special characters safely."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _tone_samples(freq: float, duration_s: float, volume: float = 0.45) -> list[int]:
    """Generate 16-bit PCM mono sine-wave samples with 5ms fade-in/out."""
    count = max(1, int(SAMPLE_RATE * duration_s))
    fade = min(count // 2, int(SAMPLE_RATE * 0.005))
    samples = []
    for i in range(count):
        if freq <= 0:
            samples.append(0)
            continue
        env = 1.0
        if fade > 0:
            if i < fade:
                env = i / fade
            elif i >= count - fade:
                env = (count - 1 - i) / fade
        val = math.sin(2.0 * math.pi * freq * (i / SAMPLE_RATE)) * volume * env
        samples.append(max(-32767, min(32767, int(val * 32767))))
    return samples


def _write_wav(path: Path, segments: list[tuple[float, float, float]]) -> Path:
    """Write a sequence of (freq_hz, duration_s, volume) segments to a WAV file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = []
    for freq, dur, vol in segments:
        pcm.extend(_tone_samples(freq, dur, vol))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(struct.pack(f"<{len(pcm)}h", *pcm))
    return path


def ensure_sounds(sound_dir: Path | None = None) -> dict[int, Path]:
    """Ensure synthesized alert WAV files exist and return {level: path}."""
    base = Path(sound_dir) if sound_dir else DEFAULT_SOUND_DIR
    specs = {
        1: (
            "early.wav",
            [(880, 0.20, 0.42), (0, 0.05, 0), (1175, 0.40, 0.48)],
        ),
        2: (
            "expansion.wav",
            [
                (988, 0.22, 0.52),
                (1319, 0.28, 0.55),
                (0, 0.14, 0),
                (988, 0.22, 0.52),
                (1319, 0.28, 0.55),
                (0, 0.14, 0),
                (988, 0.22, 0.52),
                (1319, 0.30, 0.58),
            ],
        ),
        3: (
            "shock.wav",
            [
                (1397, 0.18, 0.65),
                (1760, 0.18, 0.68),
                (1397, 0.18, 0.65),
                (1760, 0.18, 0.68),
                (0, 0.18, 0),
            ]
            * 3
            + [(1760, 0.30, 0.70)],
        ),
        -1: (
            "offline.wav",
            [(440, 0.30, 0.42), (0, 0.12, 0), (330, 0.38, 0.42)],
        ),
    }
    paths = {}
    for level, (fname, segments) in specs.items():
        p = base / fname
        if not p.exists() or p.stat().st_size < 100:
            _write_wav(p, segments)
        paths[level] = p
    return paths


def _in_quiet_hours(cfg: dict, now_ts: float | None = None) -> bool:
    """Return True if current MYT hour falls inside configured quiet hours."""
    if not cfg.get("quiet_hours_enabled", False):
        return False
    start = int(cfg.get("quiet_start_myt", 23)) % 24
    end = int(cfg.get("quiet_end_myt", 7)) % 24
    ts = datetime.now(MYT) if now_ts is None else datetime.fromtimestamp(now_ts, MYT)
    hour = ts.hour
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def should_play_sound(level: int, cfg: dict, now_ts: float | None = None) -> bool:
    """Decide whether Windows WAV audio should play for the given alert level."""
    if not cfg.get("windows_sound", True):
        return False
    if level in (2, 3):
        return True
    if level == 1:
        if not cfg.get("early_sound", True):
            return False
        return not _in_quiet_hours(cfg, now_ts)
    if level == -1:
        return not _in_quiet_hours(cfg, now_ts)
    return False


def play_sound(level: int, sound_dir: Path | None = None) -> str:
    """Play the synthesized WAV sound synchronously via winsound."""
    if winsound is None:
        return "ERR:winsound unavailable"
    paths = ensure_sounds(sound_dir)
    wav_path = paths.get(level)
    if not wav_path or not wav_path.exists():
        return "ERR:missing wav"
    try:
        winsound.PlaySound(
            str(wav_path), winsound.SND_FILENAME | winsound.SND_NODEFAULT
        )
        return "OK"
    except Exception as exc:
        return f"ERR:{type(exc).__name__}"


def show_toast(title: str, body: str, level: int = 1) -> str:
    """Display a native Windows 10/11 Toast notification (with WinForms fallback)."""
    env = os.environ.copy()
    env["RADAR_TOAST_TITLE"] = str(title)[:140]
    env["RADAR_TOAST_BODY"] = str(body)[:400]
    env["RADAR_TOAST_SCENARIO"] = "alarm" if level >= 2 else "default"
    env["RADAR_APP_ID"] = TOAST_APP_ID
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _POWERSHELL_TOAST_SCRIPT,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=flags,
        )
        if proc.returncode == 0 and (
            "TOAST_OK" in proc.stdout or "BALLOON_OK" in proc.stdout
        ):
            return "OK"
        err = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()
        return f"ERR:{err[:80]}"
    except Exception as exc:
        return f"ERR:{type(exc).__name__}"


def deliver_windows(
    level: int,
    title: str,
    body: str,
    cfg: dict,
    force_sound: bool = False,
    sound_dir: Path | None = None,
) -> dict[str, str]:
    """Deliver Windows toast notification and audible alarm according to settings."""
    if level == 0 and not force_sound:
        return {"toast": "SILENT", "sound": "SILENT"}

    toast_res = "OFF"
    if cfg.get("windows_toast", True):
        toast_res = show_toast(title, body, level=max(1, level))

    sound_res = "OFF"
    if cfg.get("windows_sound", True):
        if force_sound or should_play_sound(level, cfg):
            sound_res = play_sound(level if level in (1, 2, 3, -1) else 1, sound_dir)
        else:
            sound_res = "SILENT"

    return {"toast": toast_res, "sound": sound_res}
