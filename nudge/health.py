"""Private atomic runtime heartbeat, with no credentials or message content."""
import json
import os
import tempfile
from pathlib import Path

class Heartbeat:
    def __init__(self,path,clock):
        self.path=Path(path) if path else None
        self.clock=clock
        self.last_ok=None

    def mark(self,mode,telegram_ok=False):
        now=self.clock()
        if telegram_ok:
            self.last_ok=now
        if not self.path:
            return
        fd,tmp=tempfile.mkstemp(prefix=".nudge-health-",dir=self.path.parent)
        try:
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                json.dump({"heartbeat_epoch":now,"last_telegram_ok_epoch":self.last_ok,"mode":mode},f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
