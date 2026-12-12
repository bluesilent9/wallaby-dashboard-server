"""Private UTF-8 operational logs: seven UTC days, bounded daily storage.

Diagnostics are deliberately separate from saved profile/tax evidence. Reads and
writes both prune expired days, including after a service restart.
"""
from datetime import datetime,timezone,timedelta
from pathlib import Path
import re,threading,time

class DiagnosticLog:
    DAYS=7
    DAY_BYTES=1024*1024
    def __init__(self,root,clock=time.time):
        self.root=Path(root);self.clock=clock;self.lock=threading.RLock()
        self.request_samples={}
        self.workflow_samples={}
        with self.lock:self.prune()
    def request_timing(self,source,operation,status,started,write_started,interrupted=False,gate_wait=0,reason=None,reference=None):
        """Record slow handlers and abandoned replies using fixed route labels."""
        now=time.monotonic()
        elapsed=now-started
        if elapsed<3 and not interrupted and reason is None:return
        if not isinstance(reference,str) or not re.fullmatch('[0-9a-f]{16}',reference):reference=None
        sample=(source,operation,interrupted,reason,reference)
        try:
            with self.lock:
                if now-self.request_samples.get(sample,float('-inf'))<5:return
                self.append(source,f'{operation} · status_intended={status} · outcome='
                            f'{"reply_interrupted" if interrupted else "reply_written"}'
                            f' · handler_ms={round((write_started-started)*1000)}'
                            f' · profile_gate_wait_ms={round(gate_wait*1000)}'
                            f' · write_ms={round((now-write_started)*1000)}'
                            + (f' · reason={reason}' if reason else '')
                            + (f' · workflow_ref={reference}' if reference else ''))
                if len(self.request_samples)>=1024:
                    self.request_samples.pop(next(iter(self.request_samples)))
                self.request_samples[sample]=now
        except OSError:
            # Do not turn a completed request into a transport failure if
            # the diagnostic volume cannot be written.
            pass
    def workflow_event(self,key,message):
        """Rate-limit repeated state events, retaining a bounded sample window."""
        now=time.monotonic()
        try:
            with self.lock:
                if now-self.workflow_samples.get(key,float('-inf'))<30:return
                self.append('Desktop transaction lifecycle',message)
                if len(self.workflow_samples)>=1024:
                    self.workflow_samples.pop(next(iter(self.workflow_samples)))
                self.workflow_samples[key]=now
        except OSError:
            pass

    def prune(self):
        cutoff=datetime.fromtimestamp(self.clock(),timezone.utc).date()-timedelta(days=self.DAYS-1)
        if not self.root.exists():return
        for path in self.root.glob('diagnostics-*.log'):
            m=re.fullmatch(r'diagnostics-(\d{4}-\d{2}-\d{2})\.log',path.name)
            if m and m[1]<cutoff.isoformat():path.unlink(missing_ok=True)
    def append(self,source,message):
        with self.lock:
            self.prune();self.root.mkdir(parents=True,exist_ok=True,mode=0o700)
            now=datetime.fromtimestamp(self.clock(),timezone.utc);path=self.root/('diagnostics-'+now.strftime('%Y-%m-%d')+'.log')
            # One record per line; neither command polls nor credential payloads
            # are logged. Length bounds also contain repeated malformed errors.
            def clean(value):
                value=' '.join(str(value).split())[:1600]
                value=re.sub(r"(?i)([\"']?(?:authorization|cookie|password|passphrase|connection[_ -]?token|x-session-token)[\"']?\s*[:=]\s*)(?:Bearer\s+)?(?:[\"'][^\"']*[\"']|[^\s,;]+)",r'\1[redacted]',value)
                from agent_rpc import PRIVATE
                while match:=PRIVATE.search(value):value=value[:match.start()]+'[redacted private key]'+value[match.end():]
                return value
            raw=(now.strftime('%d/%m/%Y %H:%M:%S UTC')+' · '+clean(source)+' · '+clean(message)+'\n').encode('utf-8')
            if path.exists() and path.stat().st_size+len(raw)>self.DAY_BYTES:
                with path.open('rb') as file:
                    file.seek(max(0,path.stat().st_size-self.DAY_BYTES//2));file.readline();tail=file.read(self.DAY_BYTES//2)
                path.write_bytes(tail)
            with path.open('ab') as file:file.write(raw)
            path.chmod(0o600)
    def text(self):
        with self.lock:
            self.prune()
            if not self.root.exists():return ''
            chunks=[]
            for path in sorted(self.root.glob('diagnostics-*.log')):
                if not re.fullmatch(r'diagnostics-\d{4}-\d{2}-\d{2}\.log',path.name):continue
                with path.open('rb') as file:
                    size=path.stat().st_size
                    if size>self.DAY_BYTES:file.seek(size-self.DAY_BYTES);file.readline()
                    chunks.append(file.read(self.DAY_BYTES).decode('utf-8',errors='replace'))
            return ''.join(chunks)


    def guest_text(self):
        """Return only projected service events from the fixed rotating Server log."""
        timestamp = r'[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} UTC'
        lifecycle = re.compile(
            r'^(' + timestamp + r') · Desktop transaction lifecycle · '
            r'(agent_registration|agent_reconnected|agent_disconnected|agent_connection_expired)'
            r' · node_ref=[0-9a-f]{16}$')
        service = re.compile(
            r'^(' + timestamp + r') · Service · Wallet Server '
            r'(V[0-9]+ Build [0-9]+) listeners ready · pid=[0-9]+$')
        cutoff = datetime.fromtimestamp(self.clock(),timezone.utc).date()
        projected = []
        with self.lock:
            for day in range(self.DAYS):
                path = self.root / ('diagnostics-' + (cutoff - timedelta(days=day)).isoformat() + '.log')
                if path.is_symlink() or not path.is_file():
                    continue
                with path.open('rb') as file:
                    size = file.seek(0, 2)
                    file.seek(max(0, size - 32768))
                    for line in reversed(file.read(32768).decode('utf-8', errors='replace').splitlines()):
                        match = lifecycle.fullmatch(line)
                        if match:
                            projected.append(match[1] + ' · ' + match[2])
                        elif match := service.fullmatch(line):
                            projected.append(match[1] + ' · Wallet Server ' + match[2] + ' listeners ready')
                        if len(projected) >= 256:
                            break
                if len(projected) >= 256:
                    break
        return '\n'.join(['Wallaby Wallet Server · redacted service diagnostics',
                          *reversed(projected)]) + '\n'
