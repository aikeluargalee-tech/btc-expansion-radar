import getpass, json, urllib.request, urllib.parse, secrets, os, subprocess
from pathlib import Path

file=Path(os.environ.get('LOCALAPPDATA','.'))/'BTCExpansionRadarV1'/'bot.dat'

def protect(value,save):
    command='''$ErrorActionPreference="Stop"; Add-Type -AssemblyName System.Security
$s=[Console]::ReadLine()
$u=[Text.Encoding]::UTF8
$p=[Security.Cryptography.ProtectedData]
'''
    command+=('[Convert]::ToBase64String($p::Protect($u.GetBytes($s),$null,"CurrentUser"))' if save else
              '$u.GetString($p::Unprotect([Convert]::FromBase64String($s),$null,"CurrentUser"))')
    return subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-Command',command],
        input=value+'\n',text=True,stderr=subprocess.DEVNULL).strip()

def load():
    return json.loads(protect(file.read_text(),False)) if file.exists() else None

def api(token,method,**data):
    req=urllib.request.Request('https://api.telegram.org/bot'+token+'/'+method,
       urllib.parse.urlencode(data).encode())
    with urllib.request.urlopen(req,timeout=7) as f:
        response=json.load(f)
    if not response['ok']:
        raise ValueError()
    return response['result']

def send(bot,msg,silent=False):
    return api(bot[0],'sendMessage',chat_id=bot[1],text=msg,disable_notification=str(silent).lower())

def setup():
    token=getpass.getpass('Paste dedicated bot token (hidden), then Enter: ').strip()
    name=api(token,'getMe')['username']
    code=secrets.token_hex(4)
    input(f'Open @{name} in Telegram, tap Start and send this exact message: {code}\nThen press Enter here. ')
    updates=api(token,'getUpdates',offset=-20)
    for u in reversed(updates):
        m=u.get('message',{})
        if m.get('text')==code and m['chat']['type']=='private':
            bot=[token,m['chat']['id']]
            send(bot,'BTC Radar | Sound test. No market event.')
            file.parent.mkdir(exist_ok=True)
            file.write_text(protect(json.dumps(bot),True))
            print('Paired. Check your phone.')
            return
    print('Code missing. Run setup again with a new, dedicated bot.')
if __name__=='__main__':
    import sys
    try:
        if 'test' in sys.argv:
            send(load(),'BTC Radar | Locked phone sound test. No market event.')
            print('Telegram accepted the test. Check your phone.')
        else:
            setup()
    except Exception:
        print('Could not complete. Check internet, bot token and pairing. Use a new bot.')
        sys.exit(1)
