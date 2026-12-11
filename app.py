import os
import sys

# Ensure current directory and site-packages are on python path
base_dir = os.path.dirname(os.path.abspath(__file__))
site_pkgs = os.path.join(base_dir, "site-packages")
if os.path.exists(site_pkgs) and site_pkgs not in sys.path:
    sys.path.insert(0, site_pkgs)
if base_dir not in sys.path:
    sys.path.insert(0, base_dir)

# Re-export app and engine from mailer
from mailer import app, engine, ProxyIMAP4_SSL, MailerEngine

application = app

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 8080))
    host = os.environ.get("HOST", "0.0.0.0")
    print("=======================================")
    print(" KRITOS V2.3 Web Dashboard Starting...")
    print(f" Listening on http://{host}:{port}")
    print(" Wasmer & Docker Ready: PORT=" + str(port))
    print("=======================================")
    app.run(host=host, port=port, threaded=True, debug=False)
