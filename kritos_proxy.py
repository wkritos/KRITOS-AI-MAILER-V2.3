#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KRITOS PROXY v1.0
==================
أداة قوية لجلب وتشيك البروكسيات المجانية.

دورة العمل:
  START → تحميل المصادر → جمع البروكسيات → تحديث beforecheck.txt
  → فحص → إعادة اختبار → واش عندنا 100؟
  → حفظ (المؤكدة / المتوفرة) → proxies.txt → END

Ctrl+C: كيوقف فوري ويحفظ اللي لقى فـ proxies.txt.
"""

import os
import sys
import json
import time
import signal
import argparse
import imaplib
import socket
import ssl
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from proxy_utils import create_proxy_socket, mask_proxy, normalize_proxy

try:
    import socks
except ImportError:
    socks = None

PROXY_ERROR = socks.ProxyError if socks is not None else OSError

# ======================== الإعدادات ========================
DEFAULT_TARGET = 100
DEFAULT_THREADS = 5         # عدد منخفض لتجنب الضغط على خادم IMAP
DEFAULT_TIMEOUT = 8
CONFIG_FILE = "mailer_config.json"

SOURCES_FILE = "sources.json"
BEFORECHECK_FILE = "beforecheck.txt"
PARTIAL_FILE = "proxies_partial.txt"
OUTPUT_FILE = "proxies.txt"

DEFAULT_SOURCES = {
    "xyzs996":   "https://raw.githubusercontent.com/xyzs996/free-proxy-health-list/main/all.txt",
    "monosans":  "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/all.txt",
    "KangProxy": "https://cdn.jsdelivr.net/gh/officialputuid/KangProxy@main/xResults/Proxies.txt",
    "Thordata":  "https://raw.githubusercontent.com/Thordata/awesome-free-proxy-list/main/proxies/all.txt",
}


def configure_output_encoding():
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="backslashreplace")


# ======================== إدارة المصادر ========================
def load_sources():
    if os.path.exists(SOURCES_FILE):
        try:
            with open(SOURCES_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return DEFAULT_SOURCES.copy()


def save_sources(sources):
    with open(SOURCES_FILE, "w", encoding="utf-8") as f:
        json.dump(sources, f, indent=2, ensure_ascii=False)


def handle_sources(args):
    if not args:
        print("❌ استعمل: --sources list|add|remove|update|reset")
        return
    action = args[0].lower()
    sources = load_sources()

    if action == "list":
        print(f"\n📋 المصادر الحالية ({len(sources)}):\n")
        for i, (name, url) in enumerate(sources.items(), 1):
            print(f"  {i}. {name}")
            print(f"     {url}\n")

    elif action == "add":
        if len(args) < 3:
            print("❌ الاستخدام: --sources add <name> <url>")
            return
        sources[args[1]] = args[2]
        save_sources(sources)
        print(f"✅ تمت إضافة المصدر '{args[1]}'")

    elif action == "remove":
        if len(args) < 2:
            print("❌ الاستخدام: --sources remove <name>")
            return
        if args[1] in sources:
            del sources[args[1]]
            save_sources(sources)
            print(f"✅ تم حذف '{args[1]}'")
        else:
            print(f"❌ '{args[1]}' غير موجود")

    elif action == "update":
        if len(args) < 3:
            print("❌ الاستخدام: --sources update <name> <url>")
            return
        if args[1] not in sources:
            print(f"❌ '{args[1]}' غير موجود. استعمل 'add' أولاً.")
            return
        sources[args[1]] = args[2]
        save_sources(sources)
        print(f"✅ تم تحديث '{args[1]}'")

    elif action == "reset":
        save_sources(DEFAULT_SOURCES.copy())
        print(f"✅ تم إرجاع المصادر الافتراضية ({len(DEFAULT_SOURCES)})")

    else:
        print(f"❌ إجراء غير معروف: {action}")
        print("استعمل: list | add | remove | update | reset")


# ======================== الجلب والتشيك ========================
def format_proxy(line):
    line = line.strip()
    if not line or line.startswith("#"):
        return ""
    try:
        return normalize_proxy(line)
    except ValueError:
        return ""


def fetch_from_source(name, url):
    try:
        r = requests.get(url, timeout=20)
        r.raise_for_status()
        proxies = []
        invalid_count = 0
        for line in r.text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            proxy = format_proxy(line)
            if proxy:
                proxies.append(proxy)
            else:
                invalid_count += 1
        return name, proxies, None, invalid_count
    except Exception as e:
        return name, [], str(e), 0


def load_imap_config(server_override=None):
    if not os.path.exists(CONFIG_FILE):
        raise FileNotFoundError(f"{CONFIG_FILE} was not found.")

    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)

    server = server_override or config.get("watch_server")
    if not server:
        raise ValueError(
            f"{CONFIG_FILE} must contain watch_server set to an IMAP test server "
            "you own or are authorized to test."
        )
    return {"server": server}


if hasattr(imaplib, "IMAP4_SSL"):
    class ProxyIMAP4_SSL(imaplib.IMAP4_SSL):
        def __init__(self, host, proxy, timeout):
            self.proxy_info = proxy
            super().__init__(host, timeout=timeout)

        def _create_socket(self, timeout):
            if socks is None:
                raise RuntimeError("PySocks is required for IMAP proxy checks.")

            sock = create_proxy_socket(
                self.proxy_info,
                self.host,
                self.port,
                timeout,
                socks,
                socket,
            )
            return ssl.create_default_context().wrap_socket(
                sock, server_hostname=self.host
            )
else:
    ProxyIMAP4_SSL = None


def check_proxy(proxy, timeout, imap_config):
    if socks is None or ProxyIMAP4_SSL is None:
        return None, "PySocks/IMAP SSL support unavailable"

    mail = None
    try:
        mail = ProxyIMAP4_SSL(imap_config["server"], proxy, timeout)
        greeting = mail.welcome
        if not greeting:
            return None, "IMAP TLS connected but server greeting was empty"
        return proxy, None
    except (socket.timeout, TimeoutError):
        return None, "proxy/IMAP connection timed out"
    except ssl.SSLError:
        return None, "IMAP TLS handshake failed"
    except imaplib.IMAP4.error:
        return None, "IMAP server greeting/protocol failed"
    except PROXY_ERROR:
        return None, "proxy negotiation failed (check protocol, endpoint, and proxy authentication)"
    except ValueError:
        return None, "invalid proxy address or unsupported proxy type"
    except OSError as e:
        return None, f"proxy/IMAP network connection failed ({type(e).__name__})"
    except Exception as e:
        return None, f"IMAP test error: {type(e).__name__}"
    finally:
        if mail is not None:
            try:
                mail.shutdown()
            except (OSError, imaplib.IMAP4.error):
                pass


def save_partial(working):
    """حفظ النتائج المؤقتة."""
    if not working:
        return
    with open(PARTIAL_FILE, "w", encoding="utf-8") as f:
        for p in working:
            f.write(p + "\n")


def check_batch(proxies, threads, timeout, label, imap_config, target=None):
    """
    كتشيك مجموعة بروكسيات.
    كترجع (working_list, interrupted: bool).
    Ctrl+C → توقف فوري + حفظ اللي لقى.
    """
    working = []
    total = len(proxies)
    done = 0
    start = time.time()
    interrupted = False
    failures = {}
    futures = {}

    ex = ThreadPoolExecutor(max_workers=threads)
    try:
        futures = {
            ex.submit(check_proxy, p, timeout, imap_config): p
            for p in proxies
        }
        for fut in as_completed(futures):
            done += 1
            try:
                res, failure_reason = fut.result()
            except Exception:
                res, failure_reason = None, "unexpected checker error"

            if res:
                working.append(res)
                print(f"  ✅ [{label} #{len(working)}] {mask_proxy(res)}", flush=True)
            elif failure_reason:
                failures[failure_reason] = failures.get(failure_reason, 0) + 1

            if done % 50 == 0 or done == total:
                print(f"  ⏳ {label}: {done}/{total} | خدامين: {len(working)}", flush=True)

            if target and len(working) >= target:
                print(f"  🎯 وصلنا لـ {target} فـ '{label}'، كنوقفو.")
                break

    except KeyboardInterrupt:
        interrupted = True
        print(f"\n  ⚠️  Ctrl+C — كنوقفو فوراً فـ '{label}'...")

    finally:
        # 🔑 إلغاء المهام المعلقة بلا ما نستنى
        for f in futures:
            f.cancel()
        ex.shutdown(wait=False, cancel_futures=True)

        # 💾 حفظ النتائج المؤقتة
        if working:
            save_partial(working)
            print(f"  💾 تحفظو {len(working)} بروكسي فـ '{PARTIAL_FILE}' (مؤقت)")

        elapsed = time.time() - start
        tag = "⏸️ متوقف" if interrupted else "✅"
        print(f"  ⏱️  {label}: {tag} فـ {elapsed:.1f}s | خدامين: {len(working)}/{done}\n")
        if failures:
            print("  أسباب الفشل:")
            for reason, count in sorted(failures.items()):
                print(f"    - {reason}: {count}")

    return working, interrupted


# ======================== الحفظ النهائي ========================
def finalize(working, target, reason=None):
    """كتحفظ النتائج فـ proxies.txt وكتنضف الملف المؤقت."""
    if reason:
        print(f"\n🛑 توقف: {reason}")

    if not working:
        print("   ⚠️  ما كاينش بروكسي خدام باش يتحفظ.")
        if os.path.exists(PARTIAL_FILE):
            os.remove(PARTIAL_FILE)
        # نكتبو ملف فارغ باش نمسحو أي نسخة قديمة
        open(OUTPUT_FILE, "w").close()
        print(f"   📄 '{OUTPUT_FILE}' تصفّر.")
        return

    final = working[:target]
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        for p in final:
            f.write(p + "\n")

    if os.path.exists(PARTIAL_FILE):
        os.remove(PARTIAL_FILE)

    if reason:
        print(f"   ✅ تحفظو {len(final)} بروكسي فـ '{OUTPUT_FILE}'")
        print(f"   📌 هادو غير اللي تشيكو قبل التوقف — ماشي القائمة الكاملة.")
        print(f"   🔁 عاود شغل السكريبت باش تكمل.")
    else:
        status = "المؤكدة ✅" if len(working) >= target else "المتوفرة ⚠️"
        print(f"\n  ✅ تحفظو {len(final)} بروكسي — النوع: {status}")
        print(f"  📁 الملف: {OUTPUT_FILE}")


# ======================== الدورة الرئيسية ========================
def run_script(target, threads, timeout, server=None):
    print("=" * 60)
    print("        KRITOS PROXY v1.0")
    print("=" * 60)
    print(f"🎯 الهدف: {target} | 🧵 الثريدات: {threads} | ⏱️ timeout: {timeout}s")
    print("💡 Ctrl+C = توقف فوري + حفظ اللي لقى\n")

    try:
        imap_config = load_imap_config(server)
    except (OSError, ValueError, json.JSONDecodeError) as e:
        print(f"❌ تعذر تحميل إعدادات IMAP: {e}")
        return
    print(f"📬 اختبار IMAP على الخادم: {imap_config['server']}")

    sources = load_sources()
    if not sources:
        print("❌ ما كاينش مصادر. استعمل --sources add ...")
        return

    # --- [1/6] تحميل المصادر ---
    print(f"📥 [1/6] تحميل {len(sources)} مصدر...")
    all_raw = []
    for name, url in sources.items():
        print(f"  → {name}", end=" ... ", flush=True)
        nm, proxies, err, invalid_count = fetch_from_source(name, url)
        if err:
            print(f"❌ ({err[:60]})")
        else:
            invalid_note = f" | صيغ غير صالحة: {invalid_count}" if invalid_count else ""
            print(f"✅ {len(proxies)}{invalid_note}")
            all_raw.extend(proxies)

    # --- [2/6] جمع + حيد التكرار ---
    print("\n🧹 [2/6] جمع البروكسيات (حيد التكرار)...")
    unique = list(dict.fromkeys(all_raw))
    print(f"  📊 خام: {len(all_raw)} | فريد: {len(unique)}\n")
    if not unique:
        print("❌ ما لقيناش بروكسيات.")
        return

    # --- [3/6] تحديث beforecheck.txt ---
    print(f"📝 [3/6] تحديث {BEFORECHECK_FILE}...")
    with open(BEFORECHECK_FILE, "w", encoding="utf-8") as f:
        for p in unique:
            f.write(p + "\n")
    print(f"  ✅ تحفظو {len(unique)} بروكسي فـ {BEFORECHECK_FILE}\n")

    # --- [4/6] الفحص ---
    print(f"🔍 [4/6] فحص {len(unique)} بروكسي...")
    round1, interrupted = check_batch(
        unique, threads, timeout, "فحص IMAP", imap_config
    )

    if interrupted:
        finalize(round1, target, reason="Ctrl+C فـ مرحلة الفحص")
        return

    if not round1:
        print("❌ ما كاينش بروكسي خدام بعد الفحص.")
        finalize([], target)
        return

    # --- [5/6] إعادة اختبار الناجحة ---
    print(f"🔁 [5/6] إعادة اختبار {len(round1)} بروكسي ناجح...")
    confirmed, interrupted = check_batch(
        round1, threads, timeout, "تأكيد IMAP", imap_config, target=target,
    )

    if interrupted:
        finalize(confirmed if confirmed else round1, target,
                 reason="Ctrl+C فـ إعادة الاختبار")
        return

    # --- [6/6] الحفظ النهائي ---
    print("💾 [6/6] حفظ النتائج...")
    finalize(confirmed, target)

    print("\n" + "=" * 60)
    print("        KRITOS PROXY v1.0 — END")
    print("=" * 60)


# ======================== CLI ========================
def main():
    configure_output_encoding()
    parser = argparse.ArgumentParser(
        prog="kritos_proxy.py",
        description="KRITOS PROXY v1.0 — أداة جلب وتشيك البروكسيات",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""أمثلة:
  python kritos_proxy.py --kritos                    # تشغيل
  python kritos_proxy.py run                         # نفس الشي
  python kritos_proxy.py --threads 5                 # 5 ثريدات
  python kritos_proxy.py --target 200 --threads 5    # هدف وثريدات مخصصة
  python kritos_proxy.py --timeout 5                 # timeout أقصر
  python kritos_proxy.py --server imap.example.test  # خادم IMAP مصرح بفحصه
  python kritos_proxy.py --sources list              # عرض المصادر
  python kritos_proxy.py --sources add mysrc https://example.com/proxies.txt
  python kritos_proxy.py --sources remove mysrc
  python kritos_proxy.py --sources update mysrc https://newurl.txt
  python kritos_proxy.py --sources reset             # إرجاع الافتراضية
""",
    )
    parser.add_argument("command", nargs="?", default=None,
                        help="أمر اختياري: run | kritos")
    parser.add_argument("--kritos", action="store_true", help="تشغيل السكريبت")
    parser.add_argument("--threads", type=int, default=DEFAULT_THREADS,
                        help=f"عدد الثريدات (افتراضي: {DEFAULT_THREADS})")
    parser.add_argument("--target", type=int, default=DEFAULT_TARGET,
                        help=f"الهدف (افتراضي: {DEFAULT_TARGET})")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                        help=f"timeout بالثواني (افتراضي: {DEFAULT_TIMEOUT})")
    parser.add_argument("--server", default=None,
                        help="خادم IMAP اختباري تملكه أو مصرح لك بفحصه")
    parser.add_argument("--sources", nargs="+", metavar="ARG",
                        help="إدارة المصادر: list | add <name> <url> | remove <name> | update <name> <url> | reset")

    args = parser.parse_args()

    if args.sources:
        handle_sources(args.sources)
        return

    if args.kritos or (args.command and args.command.lower() in ("run", "kritos")):
        run_script(args.target, args.threads, args.timeout, args.server)
        return

    parser.print_help()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        # هادي كتلتقط Ctrl+C إلا وقع برا check_batch (مثلاً وسط الجلب)
        print("\n\n⚠️ توقف بواسطة المستخدم (Ctrl+C).")
        # نحاولو نحفظو اللي كاين فـ partial
        if os.path.exists(PARTIAL_FILE):
            try:
                with open(PARTIAL_FILE, "r", encoding="utf-8") as pf:
                    lines = [l.strip() for l in pf if l.strip()]
                if lines:
                    with open(OUTPUT_FILE, "w", encoding="utf-8") as of:
                        for l in lines:
                            of.write(l + "\n")
                    print(f"💾 تحفظو {len(lines)} بروكسي فـ '{OUTPUT_FILE}' من الملف المؤقت.")
            except Exception:
                pass
        sys.exit(130)