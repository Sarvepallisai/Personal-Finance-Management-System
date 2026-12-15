from pathlib import Path

from django.conf import settings
from django.utils import timezone


def send_sms_simulated(mobile, message):
    # Local demonstration only: nothing is sent over any network.
    path = Path(settings.SMS_LOG_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"[{timezone.now().isoformat()}] TO {mobile}: {message}\n")
    print(f"\n[SIMULATED SMS] To {mobile}: {message}\n", flush=True)
    return True
