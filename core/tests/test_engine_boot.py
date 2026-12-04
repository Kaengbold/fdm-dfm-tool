"""What the browser engine imports when it starts (T-647): Pyodide compiles every module from source on each boot,
so modules only some calls need are imported inside those calls."""
import subprocess
import sys

# Standard-library chains no call needs at boot: xml.sax.saxutils alone pulls in urllib, http and email.
NOT_AT_BOOT = ("xml.sax", "urllib.request", "http.client", "email.parser")


def test_the_engine_boots_without_the_web_and_mail_modules():
    script = "import sys, fdmcore.api; print([m for m in %r if m in sys.modules])" % (NOT_AT_BOOT,)
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"
