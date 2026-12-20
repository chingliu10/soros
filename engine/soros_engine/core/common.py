from datetime import datetime, timezone
UTC=timezone.utc
def stamp(ms):return datetime.fromtimestamp(int(ms)/1000,UTC).isoformat()
class SafetyStop(RuntimeError):pass
class NotReady(RuntimeError):pass
