"""Host-owned, bounded demo signal agents. No remote shell or executable selection."""
import hashlib
import hmac
import os
from pathlib import Path
import subprocess
import sys
import time

def slot_credentials(parent,token,number):
    if type(number) is not int or not 2<=number<=4 or not parent or len(parent)>40 or not all(c.isascii() and (c.isalnum() or c in '_-') for c in parent):
        raise ValueError('Invalid managed signal slot identity')
    ident=f'{parent}__slot{number}'
    secret=hmac.new(token.encode(),f'soros-slot-v1:{ident}'.encode(),hashlib.sha256).hexdigest()
    return ident,secret

def same_demo(account,expected,symbol):
    return bool(account and expected and account.get('mode')==0
        and str(account.get('login'))==expected.get('login')
        and account.get('server')==expected.get('server')
        and account.get('currency')==expected.get('currency')
        and symbol==expected.get('symbol'))

class ManagedSignalSlots:
    def __init__(self,host,url,token,symbol,terminal,root):
        self.host=host;self.url=url;self.token=token;self.symbol=symbol;self.terminal=terminal
        self.root=Path(root).resolve()/'managed-signal-slots';self.children={};self.last_start={}
    def sync(self,rows,account,online):
        if not isinstance(rows,list) or len(rows)>3:return
        for row in rows:
            try:
                if not isinstance(row,dict):continue
                number=row.get('slot_number');ident,secret=slot_credentials(self.host,self.token,number)
                if row.get('id')!=ident:continue
                expected={k:row.get(k) for k in ('login','server','currency','symbol')}
                if not online or not same_demo(account,expected,self.symbol):continue
                child=self.children.get(ident)
                if child is not None and child.poll() is None:continue
                now=time.monotonic()
                if now-self.last_start.get(ident,-1000)<30:continue
                self.last_start[ident]=now
                root=self.root/str(number);root.mkdir(parents=True,exist_ok=True)
                env=os.environ.copy()
                # Child cannot inherit real-account permission or the host token.
                for key in ('SOROS_REAL_ARM','SOROS_REAL_MAX_RISK','SOROS_REAL_MAX_LOTS','SOROS_WORKER_TOKEN','SOROS_TERMINAL'):
                    env.pop(key,None)
                env.update(SOROS_API_URL=self.url,SOROS_WORKER_ID=ident,SOROS_WORKER_TOKEN=secret,
                           SOROS_SYMBOL=self.symbol,SOROS_DATA_DIR=str(root),
                           SOROS_SLOT_EXPECTED_LOGIN=expected['login'],SOROS_SLOT_EXPECTED_SERVER=expected['server'],
                           SOROS_SLOT_EXPECTED_CURRENCY=expected['currency'])
                if self.terminal:env['SOROS_TERMINAL']=self.terminal
                with (root/'supervisor.log').open('ab') as f:
                    self.children[ident]=subprocess.Popen([sys.executable,'-m','soros_engine.agent','--env',os.devnull,'--managed-child'],
                        env=env,stdin=subprocess.DEVNULL,stdout=f,stderr=f,
                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0)
                print('Managed signal worker started:',ident,flush=True)
            except (ValueError,TypeError,KeyError,OSError) as e:
                # Never interfere with the host's current trading lease on a provisioning error.
                print('Managed signal worker provisioning failed:',type(e).__name__,flush=True)
    def close(self):
        # Only terminate read-only slot supervisors under our ownership.
        # Their strategy processes lose entry leases and can be recovered from local state.
        for child in self.children.values():
            try:
                if child.poll() is None:child.terminate()
            except OSError:pass
