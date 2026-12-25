"""Check our SOAP adapter against the real core. Read-only: it logs in and looks up one member.

    python -m scripts.probe_core        # needs CORE_PASSWORD in .env or the environment
Prints the service's operation list, then tries Login and a member lookup with the names in
app/core/contract.py. If a call faults, edit contract.py to match what the service prints.
"""
import os
import re
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.config import settings  # noqa: E402
from app.core.soap_client import CoreClient, build_envelope  # noqa: E402

URL = settings.core_url
if not settings.core_password:
    sys.exit("Set CORE_PASSWORD first (it is in the assignment brief).")

for suffix in ("?wsdl", "?WSDL", "wsdl", ""):
    try:
        r = httpx.get(URL.rstrip("/") + "/" + suffix if suffix and not suffix.startswith("?") else URL + suffix, timeout=20)
    except httpx.HTTPError as e:
        print("GET", suffix, "failed:", e)
        continue
    print(f"\n=== GET {suffix or '/'} -> {r.status_code} {r.headers.get('content-type')}")
    print(r.text[:3000])
    ops = sorted(set(re.findall(r'operation\s+name="([^"]+)"', r.text)))
    if ops:
        print("\nOperations in WSDL:", ops)
        print("Target namespace:", re.findall(r'targetNamespace="([^"]+)"', r.text)[:2])
        break

print("\n=== Login envelope we send:\n", build_envelope("login", {"username": "sandbox", "password": "***"}))
c = CoreClient(max_attempts=2)
try:
    print("\nMember STH2400074:", c.get_member(os.getenv("PROBE_POLICY", "STH2400074")))
    print("Our contract works against the real core.")
except Exception as e:
    print("\nCall failed:", type(e).__name__, e)
    print("Edit app/core/contract.py (operation names, field names, namespace) to match the WSDL above and re-run.")
