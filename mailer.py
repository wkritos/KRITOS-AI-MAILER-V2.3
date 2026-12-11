import os
import sys
import json
import time
import threading
import subprocess
from threading import Thread, RLock
from collections import deque
try:
    import smtplib
except ImportError:
    smtplib = None

try:
    import imaplib
except ImportError:
    imaplib = None

try:
    import socks
except ImportError:
    socks = None

try:
    import socket
except ImportError:
    socket = None

try:
    import ssl
except ImportError:
    ssl = None

import email
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from datetime import datetime
import random
import string
from flask import Flask, render_template, request, jsonify
from proxy_utils import create_proxy_socket, mask_proxy

IMAP_PROXY_MAX_ATTEMPTS = 10
IMAP_PROXY_CONNECT_TIMEOUT = 5

if imaplib is not None and hasattr(imaplib, 'IMAP4_SSL'):
    class ProxyIMAP4_SSL(imaplib.IMAP4_SSL):
        def __init__(self, host, port=getattr(imaplib, 'IMAP4_SSL_PORT', 993), proxy_info=None, timeout=None):
            self.proxy_info = proxy_info
            super().__init__(host, port, timeout=timeout)

        def _create_socket(self, timeout):
            if not self.proxy_info:
                return super()._create_socket(timeout)
            if socks is None:
                raise RuntimeError("Proxy support is unavailable because PySocks is not installed.")
            if socket is None:
                raise RuntimeError("Socket support is unavailable in this runtime environment.")
            
            sock = create_proxy_socket(
                self.proxy_info,
                self.host,
                self.port,
                timeout,
                socks,
                socket,
            )
            
            return self.ssl_context.wrap_socket(sock, server_hostname=self.host)
else:
    class ProxyIMAP4_SSL:
        def __init__(self, *args, **kwargs):
            pass

app = Flask(__name__)

CONFIG_FILE = "mailer_config.json"
DEFAULT_WATCH_USER = ""
DEFAULT_WATCH_PASS = ""

def detect_imap(email_addr):
    if not email_addr or '@' not in email_addr:
        return ""
    domain = email_addr.split('@')[1].lower()
    imap_map = {
        'gmail.com': 'imap.gmail.com',
        'googlemail.com': 'imap.gmail.com',
        'outlook.com': 'outlook.office365.com',
        'hotmail.com': 'outlook.office365.com',
        'live.com': 'outlook.office365.com',
        'yahoo.com': 'imap.mail.yahoo.com',
        'yandex.com': 'imap.yandex.com',
        'mail.ru': 'imap.mail.ru',
        'aol.com': 'imap.aol.com',
        'mail.de': 'imap.mail.de',
    }
    return imap_map.get(domain, f'imap.{domain}')

class MailerEngine:
    def __init__(self):
        self.smtp_list = []
        self.target_emails = []
        self.running = False
        self.paused = False
        self.current_smtp_idx = 0
        self.sent_count = 0
        self.fail_count = 0
        self.lock = RLock()
        self.stop_flag = False
        
        self.sending_right_now = []
        self.emails_sent = []
        self.email_errors = []
        
        self.logs = []
        self.log_id_counter = 1
        
        self.watch_user = DEFAULT_WATCH_USER
        self.watch_pass = DEFAULT_WATCH_PASS
        self.watch_server = ""
        self.from_name = 'Support Team'
        self.subject = 'Update Notification'
        self.html_body = '<html><body><h1>Hello</h1><p>Test email</p></body></html>'
        self.is_html = True
        self.threads_count = 5
        self.delay_sec = 2
        self.batch_size = 20
        self.skip_test = True
        self.test_email = ""
        self.test_use_html_message = False
        self.link_url = ""
        self.imap_wait_sec = 10
        
        self.smtp_raw = ""
        self.targets_raw = ""
        
        self.load_config()

    def log(self, msg, tag='info'):
        ts = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.logs.append({
                'id': self.log_id_counter,
                'time': ts,
                'msg': msg,
                'tag': tag
            })
            self.log_id_counter += 1
            if len(self.logs) > 500:
                self.logs.pop(0)
        try:
            print(f"[{ts}] {msg}")
        except UnicodeEncodeError:
            print(f"[{ts}] {msg.encode('ascii', 'ignore').decode('ascii')}")
        except Exception:
            pass

    def load_config(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, 'r') as f:
                    cfg = json.load(f)
                self.watch_user = cfg.get('watch_user', DEFAULT_WATCH_USER)
                self.watch_pass = cfg.get('watch_pass', DEFAULT_WATCH_PASS)
                self.watch_server = cfg.get('watch_server', '')
                self.from_name = cfg.get('from_name', 'Support Team')
                self.subject = cfg.get('subject', 'Update Notification')
                self.html_body = cfg.get('html_body', '<html><body><h1>Hello</h1><p>Test email</p></body></html>')
                self.is_html = cfg.get('is_html', True)
                self.threads_count = cfg.get('threads', 5)
                self.delay_sec = cfg.get('delay', 2)
                self.batch_size = cfg.get('batch_size', 20)
                self.skip_test = cfg.get('skip_test', True)
                self.test_email = cfg.get('test_email', "")
                self.test_use_html_message = cfg.get('test_use_html_message', False)
                self.link_url = cfg.get('link_url', "")
                self.imap_wait_sec = cfg.get('imap_wait_sec', 10)
                self.smtp_raw = cfg.get('smtp_raw', "")
                self.targets_raw = cfg.get('targets_raw', "")
                self.parse_raw_data()
            except Exception as e:
                print("Error loading config:", e)

    def save_config(self):
        try:
            cfg = {
                'watch_user': self.watch_user,
                'watch_pass': self.watch_pass,
                'watch_server': self.watch_server,
                'from_name': self.from_name,
                'subject': self.subject,
                'html_body': self.html_body,
                'is_html': self.is_html,
                'threads': self.threads_count,
                'delay': self.delay_sec,
                'batch_size': self.batch_size,
                'skip_test': self.skip_test,
                'test_email': self.test_email,
                'test_use_html_message': self.test_use_html_message,
                'link_url': self.link_url,
                'imap_wait_sec': self.imap_wait_sec,
                'smtp_raw': self.smtp_raw,
                'targets_raw': self.targets_raw
            }
            with open(CONFIG_FILE, 'w') as f:
                json.dump(cfg, f, indent=2)
        except:
            pass

    def parse_raw_data(self):
        self.smtp_list = []
        
        old_statuses = {}
        if hasattr(self, 'smtp_statuses'):
            for s in self.smtp_statuses:
                old_statuses[s['raw']] = s

        self.smtp_statuses = []
        
        processed_raws = set()
        
        for line in self.smtp_raw.strip().split('\n'):
            line = line.strip()
            if not line:
                continue
                
            import re
            parts = re.split(r'[|:;,]', line)
            
            if len(parts) >= 4:
                try:
                    self.smtp_list.append({
                        'host': parts[0].strip(),
                        'port': int(parts[1].strip()),
                        'user': parts[2].strip(),
                        'pass': parts[3].strip(),
                        'raw': line
                    })
                    
                    processed_raws.add(line)
                    
                    if line in old_statuses:
                        self.smtp_statuses.append(old_statuses[line])
                    else:
                        self.smtp_statuses.append({
                            'raw': line,
                            'host': parts[0].strip(),
                            'user': parts[2].strip(),
                            'status': 'untested',
                            'err': ''
                        })
                except:
                    pass
                    
        # Retain daily_ended SMTPs even if removed from the main list
        for raw, s in old_statuses.items():
            if raw not in processed_raws and s.get('status') == 'daily_ended':
                self.smtp_statuses.append(s)
        self.target_emails = [e.strip() for e in self.targets_raw.strip().split('\n') if e.strip() and '@' in e]

    def process_vars(self, text, target_email):
        if not text:
            return text
        
        user_part = target_email.split('@')[0] if '@' in target_email else target_email
        domain_part = target_email.split('@')[1] if '@' in target_email else ''
        
        rand_str = ''.join(random.choices(string.ascii_letters + string.digits, k=10))
        rand_num = str(random.randint(1000, 9999))
        rand_9digits = str(random.randint(100000000, 999999999))
        rand_ip = f"{random.randint(1,255)}.{random.randint(0,255)}.{random.randint(0,255)}.{random.randint(1,255)}"
        os_list = ['Windows 10', 'Windows 11', 'macOS 12', 'macOS 13', 'iOS 16', 'iOS 17', 'Android 13', 'Android 14']
        browser_list = ['Chrome', 'Firefox', 'Safari', 'Edge', 'Opera']
        
        replacements = {
            '[email]': target_email,
            '[user]': user_part,
            '[domain]': domain_part,
            '[date]': datetime.now().strftime("%Y-%m-%d"),
            '[time]': datetime.now().strftime("%H:%M:%S"),
            '[random_string]': rand_str,
            '[random_number]': rand_num,
            '[random_9numbers]': rand_9digits,
            '[random_ip]': rand_ip,
            '[os]': random.choice(os_list),
            '[browser]': random.choice(browser_list),
            '[KRITOS]': self.link_url
        }
        
        res = text
        for k, v in replacements.items():
            res = res.replace(k, str(v))
        return res

    def load_stats(self):
        try:
            if os.path.exists("stats.json"):
                with open("stats.json", "r") as f:
                    self.all_stats = json.load(f)
            else:
                self.all_stats = []
        except:
            self.all_stats = []

    def save_stats(self):
        try:
            with open("stats.json", "w") as f:
                json.dump(self.all_stats, f)
        except:
            pass

    def record_stat(self, smtp_host, count):
        self.load_stats()
        now = time.time()
        self.all_stats.append({"time": now, "smtp": smtp_host, "count": count})
        self.all_stats = [s for s in self.all_stats if now - s["time"] < 8 * 24 * 3600]
        self.save_stats()

    def get_24h_stats(self):
        self.load_stats()
        now = time.time()
        recent = [s for s in self.all_stats if now - s["time"] < 24 * 3600]
        total_sent = sum(s["count"] for s in recent)
        
        smtp_counts = {}
        for s in recent:
            host = s.get("smtp", "Unknown")
            smtp_counts[host] = smtp_counts.get(host, 0) + s["count"]
            
        best_smtp = "None"
        if smtp_counts:
            best_smtp = max(smtp_counts, key=smtp_counts.get)
            
        return {"total_24h": total_sent, "best_smtp": best_smtp}

    def test_imap(self, user, password, server=None):
        imap_server = server if server else detect_imap(user)
        if imaplib is None or not hasattr(imaplib, 'IMAP4_SSL'):
            return False, "IMAP SSL is not supported on this runtime environment."
        try:
            mail = self._connect_imap(imap_server, timeout=25)
            mail.login(user, password)
            mail.select("INBOX")
            mail.logout()
            return True, f"IMAP connected to {imap_server}"
        except TimeoutError:
            return False, f"Timeout connecting to {imap_server}"
        except Exception as e:
            return False, str(e)

    def _get_imap_proxy_candidates(self, preferred_proxy=None):
        if os.path.exists("proxies.txt"):
            with open("proxies.txt", "r", encoding="utf-8") as f:
                proxies = [line.strip() for line in f if line.strip()]
        else:
            proxies = []

        if preferred_proxy:
            remaining = [proxy for proxy in proxies if proxy != preferred_proxy]
            random.shuffle(remaining)
            proxies = [preferred_proxy] + remaining
        else:
            random.shuffle(proxies)

        if not proxies:
            if not os.path.exists("proxies.txt"):
                raise FileNotFoundError("IMAP proxy list proxies.txt was not found.")
            raise RuntimeError("No IMAP proxies are configured in proxies.txt.")

        return proxies[:IMAP_PROXY_MAX_ATTEMPTS]

    def _connect_imap(self, imap_server, timeout=25, proxy_info=None):
        if socks is None:
            raise RuntimeError("Proxy support is unavailable because PySocks is not installed.")
        if socket is None:
            raise RuntimeError("Socket support is unavailable in this runtime environment.")

        candidates = self._get_imap_proxy_candidates(proxy_info)
        proxy_timeout = min(timeout, IMAP_PROXY_CONNECT_TIMEOUT) if timeout is not None else IMAP_PROXY_CONNECT_TIMEOUT
        last_error = None

        for attempt, candidate in enumerate(candidates, start=1):
            try:
                endpoint = mask_proxy(candidate)
                self.log(f"Trying IMAP proxy {endpoint} ({attempt}/{len(candidates)})", 'info')
                mail = ProxyIMAP4_SSL(imap_server, timeout=proxy_timeout, proxy_info=candidate)
                self.log(f"Connected to IMAP through proxy {endpoint}", 'success')
                return mail
            except Exception as e:
                last_error = e
                self.log(f"IMAP proxy attempt {attempt}/{len(candidates)} failed: {e}", 'warning')

        raise ConnectionError(
            f"Unable to connect to IMAP through {len(candidates)} proxy/proxies. "
            f"Last error: {last_error}"
        ) from last_error

    def send_email(self, smtp_cfg, to_email, from_name, subject, body, is_html=True, batch_id=None):
        try:
            if smtp_cfg['port'] == 465:
                server = smtplib.SMTP_SSL(smtp_cfg['host'], smtp_cfg['port'], timeout=30)
            else:
                server = smtplib.SMTP(smtp_cfg['host'], smtp_cfg['port'], timeout=30)
                server.starttls()
            server.login(smtp_cfg['user'], smtp_cfg['pass'])
            msg = MIMEMultipart()
            msg['From'] = f"{from_name} <{smtp_cfg['user']}>"
            msg['To'] = to_email
            msg['Subject'] = subject
            
            if batch_id:
                msg['X-Mailer-Batch'] = batch_id
                
            if is_html:
                if batch_id:
                    body += f'\n<div style="display:none;max-height:0px;overflow:hidden;">{batch_id}</div>'
                msg.attach(MIMEText(body, 'html'))
            else:
                if batch_id:
                    body += f'\n\n{batch_id}'
                msg.attach(MIMEText(body, 'plain'))
                
            server.send_message(msg)
            server.quit()
            return True, None
        except Exception as e:
            return False, str(e)

    def test_smtps_async(self, test_email=None, test_message="Test", test_is_html=True):
        try:
            self.parse_raw_data()
            self.log("🔍 Testing all SMTPs...", 'info')
            imap_server = self.watch_server if self.watch_server else detect_imap(self.watch_user)
            
            active_raws = {s['raw'] for s in self.smtp_list}
            with self.lock:
                for s in self.smtp_statuses:
                    if s['raw'] in active_raws:
                        s['status'] = 'pending'
                    
            working = []
            failed = []
            def test_single_smtp(idx, smtp):
                if self.stop_flag: return
                with self.lock:
                    s_status = next((s for s in self.smtp_statuses if s['raw'] == smtp['raw']), None)
                    if s_status:
                        s_status['status'] = 'testing'
                
                self.log(f"  Testing #{idx+1}: {smtp['host']}:{smtp['port']}...", 'info')
                start_time = time.time()
                
                import random
                import string
                unique_id = ''.join(random.choices(string.ascii_letters + string.digits, k=8))
                target_email = test_email if test_email else self.watch_user
                
                if self.test_use_html_message:
                    test_subj = self.process_vars(self.subject, target_email)
                else:
                    test_subj = f"SMTP Test [{unique_id}]"
                    
                final_body = self.process_vars(test_message, target_email)
                final_from = self.process_vars(self.from_name, target_email)
                
                ok, err = self.send_email(smtp, target_email, final_from, test_subj, final_body, test_is_html, batch_id=unique_id)
                latency = int((time.time() - start_time) * 1000)
                
                if ok:
                    if not self.watch_user or not self.watch_pass:
                        self.log(f"    ⚠️ [#{idx+1}] IMAP watch account not set. Cannot verify INBOX.", 'warning')
                    elif target_email != self.watch_user:
                        self.log(f"    ⚠️ [#{idx+1}] Target email differs from IMAP account. Cannot verify INBOX.", 'warning')
                    else:
                        found_inbox = False
                        start_wait = time.time()
                        while time.time() - start_wait < 15:
                            if self.stop_flag: break
                            if self.check_inbox(self.watch_user, self.watch_pass, imap_server, batch_id=unique_id):
                                found_inbox = True
                                break
                            time.sleep(2)
                            
                        inbox_ok = found_inbox
                        if not inbox_ok:
                            ok = False
                            err = "Sent but NOT found in INBOX or sender mismatch"
                
                with self.lock:
                    s_status = next((s for s in self.smtp_statuses if s['raw'] == smtp['raw']), None)
                    if ok:
                        working.append(smtp)
                        if s_status:
                            s_status['status'] = 'working'
                            s_status['latency'] = latency
                            s_status['err'] = ''
                        self.log(f"    ✅ [#{idx+1}] Valid (Inbox Confirmed)", 'success')
                    else:
                        failed.append((smtp, err))
                        if s_status:
                            s_status['status'] = 'failed'
                            s_status['err'] = err
                        self.log(f"    ❌ [#{idx+1}] Failed: {err}", 'error')

            batch_size = 10
            items = list(enumerate(self.smtp_list))
            for i in range(0, len(items), batch_size):
                if self.stop_flag: break
                batch = items[i:i+batch_size]
                threads = []
                for idx, smtp in batch:
                    t = Thread(target=test_single_smtp, args=(idx, smtp))
                    threads.append(t)
                    t.start()
                
                for t in threads:
                    t.join()
                
                time.sleep(0.5)
                
            self.log(f"✅ {len(working)} working, ❌ {len(failed)} failed", 'info')
        except Exception as e:
            import traceback
            self.log(f"CRASH: {str(e)} - {traceback.format_exc()}", 'error')

    def check_inbox(self, user, password, imap_server, subject_filter=None, expected_sender=None, batch_id=None, proxy_info=None):
        if imaplib is None or not hasattr(imaplib, 'IMAP4_SSL'):
            return False
        try:
            mail = self._connect_imap(imap_server, timeout=25, proxy_info=proxy_info)
            mail.login(user, password)
            mail.select("INBOX")
            status, messages = mail.search(None, "ALL")
            if status != "OK":
                mail.logout()
                return False
            email_ids = messages[0].split()
            if not email_ids:
                mail.logout()
                return False
            for eid in email_ids[-15:]:
                status, msg_data = mail.fetch(eid, "(RFC822)")
                if status != "OK":
                    continue
                for response_part in msg_data:
                    if isinstance(response_part, tuple):
                        raw_bytes = response_part[1]
                        
                        if batch_id:
                            raw_str = raw_bytes.decode('utf-8', errors='ignore')
                            if batch_id in raw_str:
                                mail.logout()
                                return True
                            continue
                            
                        msg = email.message_from_bytes(raw_bytes)
                        subj = msg.get("Subject", "")
                        sender = msg.get("From", "")
                        if subject_filter and subject_filter.lower() not in subj.lower():
                            continue
                        if expected_sender and expected_sender.lower() not in sender.lower():
                            continue
                        mail.logout()
                        return True
            mail.logout()
            return False
        except Exception as e:
            self.log(f"IMAP connection/check failed: {e}", 'warning')
            return False

    def campaign_worker(self):
        self.parse_raw_data()
        if not self.smtp_list or not self.target_emails:
            self.log("ERROR: No SMTP or targets loaded!", 'error')
            self.finish_campaign()
            return

        imap_server = self.watch_server if self.watch_server else detect_imap(self.watch_user)
        self.log(f"Watch account: {self.watch_user} via {imap_server}", 'info')
        self.log(f"Threads: {self.threads_count}, Delay: {self.delay_sec}s, Batch size: {self.batch_size}", 'info')

        smtp_list_to_use = []
        if not self.skip_test:
            self.log("🔍 Pre-testing all SMTP servers...", 'info')
            for idx, smtp in enumerate(self.smtp_list):
                if not self.running or self.stop_flag: break
                ok, err = self.send_email(smtp, self.watch_user, self.from_name, "Test", "Test", self.is_html)
                if ok:
                    self.log(f"    ✅ {smtp['host']} Working", 'success')
                    smtp_list_to_use.append(smtp)
                else:
                    self.log(f"    ❌ {smtp['host']} Failed", 'error')
                time.sleep(0.5)
            if not smtp_list_to_use:
                self.log("❌ No working SMTP found! Aborted.", 'error')
                self.finish_campaign()
                return
        else:
            self.log("⏭️ Skipping SMTP pre-test.", 'warning')
            smtp_list_to_use = self.smtp_list[:]

        self.smtp_list = smtp_list_to_use
        self.current_smtp_idx = 0
        with self.lock:
            self.sent_count = 0
            self.fail_count = 0

        original_total = len(self.target_emails)
        sent_so_far = 0

        while len(self.target_emails) > 0 and self.running and not self.stop_flag:
            while self.paused and self.running and not self.stop_flag:
                time.sleep(0.5)
            if not self.running or self.stop_flag: break

            target_batch_size = max(1, self.batch_size - 1)
            batch_emails = self.target_emails[:target_batch_size]
            watch_email = self.watch_user
            
            all_targets_in_batch = batch_emails.copy()
            if watch_email and watch_email not in all_targets_in_batch:
                all_targets_in_batch.append(watch_email)
            
            current_batch_id = ''.join(random.choices(string.ascii_letters + string.digits, k=16))

            self.log(f"Processing batch {sent_so_far+1}-{sent_so_far+len(batch_emails)}/{original_total}", 'info')
            self.log(f"  Targets: {', '.join(all_targets_in_batch)}", 'info')
            smtp_found = False

            for attempt_idx in range(self.current_smtp_idx, len(self.smtp_list)):
                if not self.running or self.stop_flag: break
                smtp = self.smtp_list[attempt_idx]
                self.log(f"  Trying SMTP: {smtp['host']}", 'info')

                all_ok = True
                sent_local = 0
                failed_local = 0
                watch_ok = False

                def send_one(target):
                    nonlocal all_ok, sent_local, failed_local, watch_ok
                    
                    with self.lock:
                        if target not in self.sending_right_now:
                            self.sending_right_now.append(target)
                            
                    f_from = self.process_vars(self.from_name, target)
                    f_subj = self.process_vars(self.subject, target)
                    f_body = self.process_vars(self.html_body, target)
                    
                    is_watch = (target == watch_email)
                    b_id = current_batch_id if is_watch else None
                    
                    ok, err = self.send_email(smtp, target, f_from, f_subj, f_body, self.is_html, batch_id=b_id)
                    with self.lock:
                        try:
                            self.sending_right_now.remove(target)
                        except ValueError:
                            pass
                        
                        s_status = next((s for s in self.smtp_statuses if s['host'] == smtp['host'] and s['user'] == smtp['user']), None)
                        if ok:
                            if not is_watch and target not in self.emails_sent:
                                self.emails_sent.append(target)
                            sent_local += 1
                            if is_watch:
                                watch_ok = True
                                self.log(f"  Watch OK: {target}", 'success')
                            if s_status and s_status.get('status') != 'daily_ended':
                                s_status['status'] = 'working'
                        else:
                            if not is_watch and target not in self.email_errors:
                                self.email_errors.append(target)
                            failed_local += 1
                            all_ok = False
                            if is_watch:
                                self.log(f"  Watch FAILED: {target} | Err: {err}", 'error')
                            else:
                                self.log(f"    Failed to {target} | Err: {err}", 'error')
                            
                            if s_status:
                                err_str = str(err).lower()
                                is_limit = any(x in err_str for x in ['450', '452', '421', 'rate limit', 'daily', 'quota', 'exceeded'])
                                if is_limit:
                                    s_status['status'] = 'daily_ended'
                                    s_status['err'] = err
                                elif s_status.get('status') != 'daily_ended':
                                    s_status['status'] = 'failed'
                                    s_status['err'] = err

                threads = []
                for target in all_targets_in_batch:
                    if not self.running or self.stop_flag: break
                    t = Thread(target=send_one, args=(target,))
                    threads.append(t)
                    t.start()
                    if len(threads) >= self.threads_count:
                        for t in threads: t.join()
                        threads = []
                    time.sleep(0.05)

                for t in threads: t.join()
                if not self.running or self.stop_flag: break

                with self.lock:
                    self.sent_count += sent_local
                    self.fail_count += failed_local

                if not all_ok:
                    self.current_smtp_idx = (attempt_idx + 1) % len(self.smtp_list)
                    self.log("  Failures detected, switching SMTP", 'warning')
                    continue

                if watch_email:
                    self.log(f"  Live watching IMAP inbox for up to {self.imap_wait_sec}s...", 'info')
                    found_inbox = False
                    start_wait = time.time()
                    
                    while time.time() - start_wait < self.imap_wait_sec:
                        if not self.running or self.stop_flag: break
                        if self.check_inbox(self.watch_user, self.watch_pass, imap_server, batch_id=current_batch_id):
                            found_inbox = True
                            break
                        time.sleep(2)

                    if found_inbox:
                        self.log("  Batch done ✅", 'success')
                        smtp_found = True
                        self.current_smtp_idx = attempt_idx
                        break
                    else:
                        if not self.stop_flag:
                            self.log("  The pack was not found in the inbox ❌", 'error')
                            self.stop_flag = True
                        break
                else:
                    smtp_found = True
                    break

            if not smtp_found and not self.stop_flag:
                self.log("  ⚠️ All SMTPs failed for this batch.", 'error')
                
            # Always remove processed emails to prevent infinite loops and update target list
            with self.lock:
                for e in batch_emails:
                    if e in self.target_emails:
                        self.target_emails.remove(e)
                self.targets_raw = '\n'.join(self.target_emails)
                self.save_config()

            if smtp_found:
                self.record_stat(smtp['host'], len(batch_emails))
                sent_so_far += len(batch_emails)

            if self.delay_sec > 0 and len(self.target_emails) > 0:
                time.sleep(self.delay_sec)

        self.finish_campaign()

    def get_detailed_stats(self):
        self.load_stats()
        now = time.time()
        from datetime import datetime, timedelta
        
        recent = [s for s in self.all_stats if now - s["time"] < 24 * 3600]
        total_24h = sum(s["count"] for s in recent)
        
        smtp_counts_24h = {}
        for s in recent:
            host = s.get("smtp", "Unknown")
            smtp_counts_24h[host] = smtp_counts_24h.get(host, 0) + s["count"]
            
        sorted_smtps = sorted(smtp_counts_24h.items(), key=lambda x: x[1], reverse=True)
        top_smtps = [{"host": k, "count": v, "percentage": int((v/total_24h)*100) if total_24h > 0 else 0} for k, v in sorted_smtps]
        
        recent_activity = []
        for s in reversed(self.all_stats[-15:]):
            time_str = datetime.fromtimestamp(s["time"]).strftime("%H:%M")
            recent_activity.append({"time": time_str, "smtp": s["smtp"], "count": s["count"]})

        # 7-day breakdown
        daily_breakdown = {}
        for i in range(7):
            d_str = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
            daily_breakdown[d_str] = {"date": d_str, "count": 0, "smtps": {}}

        total_7d = 0
        for s in self.all_stats:
            s_time = s["time"]
            s_date = datetime.fromtimestamp(s_time).strftime("%Y-%m-%d")
            if s_date in daily_breakdown:
                daily_breakdown[s_date]["count"] += s["count"]
                total_7d += s["count"]
                host = s.get("smtp", "Unknown")
                daily_breakdown[s_date]["smtps"][host] = daily_breakdown[s_date]["smtps"].get(host, 0) + s["count"]
                
        breakdown_list = []
        for d in sorted(daily_breakdown.keys(), reverse=True):
            best_s = "None"
            if daily_breakdown[d]["smtps"]:
                best_s = max(daily_breakdown[d]["smtps"], key=daily_breakdown[d]["smtps"].get)
            breakdown_list.append({
                "date": d,
                "count": daily_breakdown[d]["count"],
                "best_smtp": best_s
            })

        return {
            "total_24h": total_24h,
            "best_smtp": top_smtps[0]["host"] if top_smtps else "None",
            "top_smtps": top_smtps[:5],
            "recent_activity": recent_activity,
            "total_7d": total_7d,
            "daily_breakdown": breakdown_list
        }

    def finish_campaign(self):
        self.running = False
        self.stop_flag = False
        self.log(f"✅ Campaign finished. Sent: {self.sent_count}, Failed: {self.fail_count}", 'success')

engine = MailerEngine()

PROXY_JOB_LOCK = RLock()
PROXY_JOB = {
    'process': None,
    'status': 'idle',
    'exit_code': None,
    'logs': deque(maxlen=500),
    'last_log_id': 0
}

def append_proxy_job_log(message):
    with PROXY_JOB_LOCK:
        PROXY_JOB['last_log_id'] += 1
        PROXY_JOB['logs'].append({
            'id': PROXY_JOB['last_log_id'],
            'time': datetime.now().strftime('%H:%M:%S'),
            'msg': message[:2000]
        })

def read_proxy_job_output(process):
    try:
        if process.stdout is not None:
            for line in process.stdout:
                message = line.rstrip('\r\n')
                if message:
                    append_proxy_job_log(message)
    except OSError as e:
        append_proxy_job_log(f"Could not read proxy checker output: {e}")
    finally:
        exit_code = process.wait()
    with PROXY_JOB_LOCK:
        if PROXY_JOB['process'] is process:
            PROXY_JOB['exit_code'] = exit_code
            PROXY_JOB['status'] = 'completed' if exit_code == 0 else 'failed'
            PROXY_JOB['process'] = None
    append_proxy_job_log(
        f"Proxy checker finished with exit code {exit_code}."
    )

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/config', methods=['GET', 'POST'])
def handle_config():
    if request.method == 'POST':
        data = request.json
        engine.watch_user = data.get('watch_user', engine.watch_user)
        engine.watch_pass = data.get('watch_pass', engine.watch_pass)
        engine.watch_server = data.get('watch_server', engine.watch_server)
        engine.from_name = data.get('from_name', engine.from_name)
        engine.subject = data.get('subject', engine.subject)
        engine.html_body = data.get('html_body', engine.html_body)
        engine.is_html = data.get('is_html', engine.is_html)
        engine.threads_count = int(data.get('threads', engine.threads_count))
        engine.delay_sec = float(data.get('delay', engine.delay_sec))
        engine.batch_size = int(data.get('batch_size', engine.batch_size))
        engine.skip_test = bool(data.get('skip_test', engine.skip_test))
        engine.test_email = data.get('test_email', engine.test_email)
        engine.test_use_html_message = bool(data.get('test_use_html_message', engine.test_use_html_message))
        engine.link_url = data.get('link_url', engine.link_url)
        engine.imap_wait_sec = int(data.get('imap_wait_sec', engine.imap_wait_sec))
        engine.smtp_raw = data.get('smtp_raw', engine.smtp_raw)
        engine.targets_raw = data.get('targets_raw', engine.targets_raw)
        engine.save_config()
        engine.parse_raw_data()
        return jsonify({'status': 'success'})
    else:
        return jsonify({
            'watch_user': engine.watch_user,
            'watch_pass': engine.watch_pass,
            'watch_server': engine.watch_server,
            'from_name': engine.from_name,
            'subject': engine.subject,
            'html_body': engine.html_body,
            'is_html': engine.is_html,
            'threads': engine.threads_count,
            'delay': engine.delay_sec,
            'batch_size': engine.batch_size,
            'skip_test': engine.skip_test,
            'test_email': engine.test_email,
            'test_use_html_message': engine.test_use_html_message,
            'link_url': engine.link_url,
            'imap_wait_sec': engine.imap_wait_sec,
            'smtp_raw': engine.smtp_raw,
            'targets_raw': engine.targets_raw
        })

@app.route('/api/start', methods=['POST'])
def start():
    with PROXY_JOB_LOCK:
        proxy_process = PROXY_JOB['process']
        proxy_running = proxy_process is not None
    if proxy_running:
        return jsonify({'status': 'error', 'message': 'Stop the proxy checker before starting a campaign.'}), 409
    if engine.running:
        return jsonify({'status': 'error', 'message': 'Already running'})
    engine.running = True
    engine.stop_flag = False
    engine.paused = False
    with engine.lock:
        engine.sent_count = 0
        engine.fail_count = 0
    engine.log("🚀 Campaign started!", 'success')
    Thread(target=engine.campaign_worker, daemon=True).start()
    return jsonify({'status': 'success'})

@app.route('/api/pause', methods=['POST'])
def pause():
    engine.paused = not engine.paused
    engine.log("⏸ Paused" if engine.paused else "▶️ Resumed", 'warning')
    return jsonify({'status': 'success', 'is_paused': engine.paused})

@app.route('/api/stop', methods=['POST'])
def stop():
    engine.stop_flag = True
    engine.running = False
    engine.paused = False
    engine.log("⏹ Stopped by user", 'error')
    return jsonify({'status': 'success'})

@app.route('/api/status', methods=['GET'])
def status():
    stats_24h = engine.get_24h_stats()
    return jsonify({
        'running': engine.running,
        'paused': engine.paused,
        'sent': engine.sent_count,
        'failed': engine.fail_count,
        'total_targets': len(engine.target_emails),
        'sending_right_now': engine.sending_right_now,
        'emails_sent': engine.emails_sent,
        'email_errors': engine.email_errors,
        'total_smtps': len(engine.smtp_list),
        'total_24h': stats_24h['total_24h'],
        'best_smtp': stats_24h['best_smtp']
    })

@app.route('/api/logs', methods=['GET'])
def logs():
    last_id = int(request.args.get('last_id', 0))
    with engine.lock:
        new_logs = [l for l in engine.logs if l['id'] > last_id]
    return jsonify({'logs': new_logs})

@app.route('/api/clear_logs', methods=['POST'])
def clear_logs():
    with engine.lock:
        engine.logs = []
    return jsonify({'status': 'success'})

@app.route('/api/proxy/status', methods=['GET'])
def proxy_checker_status():
    try:
        last_id = max(0, int(request.args.get('last_id', 0)))
    except ValueError:
        return jsonify({'status': 'error', 'message': 'Invalid log cursor.'}), 400

    with PROXY_JOB_LOCK:
        process = PROXY_JOB['process']
        running = process is not None and process.poll() is None
        logs = [entry for entry in PROXY_JOB['logs'] if entry['id'] > last_id]
        job_status = PROXY_JOB['status']
        exit_code = PROXY_JOB['exit_code']

    return jsonify({
        'status': 'success',
        'running': running,
        'job_status': job_status,
        'exit_code': exit_code,
        'server': engine.watch_server or detect_imap(engine.watch_user),
        'logs': logs
    })

@app.route('/api/proxy/start', methods=['POST'])
def start_proxy_checker():
    data = request.get_json(silent=True) or {}
    if data.get('authorized') is not True:
        return jsonify({
            'status': 'error',
            'message': 'Confirm that you are authorized to test the configured IMAP server.'
        }), 400
    if engine.running:
        return jsonify({
            'status': 'error',
            'message': 'Stop the mail campaign before starting the proxy checker.'
        }), 409

    try:
        threads = int(data.get('threads', 5))
        target = int(data.get('target', 100))
        timeout = int(data.get('timeout', 8))
    except (TypeError, ValueError):
        return jsonify({'status': 'error', 'message': 'Threads, target, and timeout must be integers.'}), 400
    if not 1 <= threads <= 5:
        return jsonify({'status': 'error', 'message': 'Threads must be between 1 and 5.'}), 400
    if not 1 <= target <= 100:
        return jsonify({'status': 'error', 'message': 'Target must be between 1 and 100.'}), 400
    if not 1 <= timeout <= 15:
        return jsonify({'status': 'error', 'message': 'Timeout must be between 1 and 15 seconds.'}), 400

    server = engine.watch_server or detect_imap(engine.watch_user)
    if not server:
        return jsonify({'status': 'error', 'message': 'Set an IMAP server in Settings first.'}), 400
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'kritos_proxy.py')
    if not os.path.isfile(script_path):
        return jsonify({'status': 'error', 'message': 'kritos_proxy.py was not found.'}), 500

    command = [
        sys.executable,
        '-u',
        script_path,
        '--kritos',
        '--threads', str(threads),
        '--target', str(target),
        '--timeout', str(timeout),
        '--server', server
    ]
    child_env = os.environ.copy()
    child_env['PYTHONIOENCODING'] = 'utf-8:backslashreplace'
    child_env['PYTHONUTF8'] = '1'

    with PROXY_JOB_LOCK:
        current_process = PROXY_JOB['process']
        if current_process is not None:
            return jsonify({
                'status': 'error',
                'message': 'A proxy checker is already running or shutting down.'
            }), 409
        try:
            process = subprocess.Popen(
                command,
                cwd=os.path.dirname(script_path),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding='utf-8',
                errors='replace',
                bufsize=1,
                env=child_env
            )
        except OSError as e:
            return jsonify({'status': 'error', 'message': f'Could not start proxy checker: {e}'}), 500

        PROXY_JOB['process'] = process
        PROXY_JOB['status'] = 'running'
        PROXY_JOB['exit_code'] = None
        PROXY_JOB['logs'].clear()
        append_proxy_job_log(f"Starting IMAP proxy check for {server}.")
        Thread(target=read_proxy_job_output, args=(process,), daemon=True).start()

    return jsonify({'status': 'success', 'job_status': 'running'})

@app.route('/api/proxy/stop', methods=['POST'])
def stop_proxy_checker():
    with PROXY_JOB_LOCK:
        process = PROXY_JOB['process']
        if process is None or process.poll() is not None:
            return jsonify({'status': 'error', 'message': 'Proxy checker is not running.'}), 409
        try:
            process.terminate()
        except OSError as e:
            return jsonify({'status': 'error', 'message': f'Could not stop proxy checker: {e}'}), 500
        PROXY_JOB['status'] = 'stopping'
        append_proxy_job_log('Stopping proxy checker...')
    return jsonify({'status': 'success', 'job_status': 'stopping'})

@app.route('/api/test_imap', methods=['POST'])
def api_test_imap():
    data = request.json
    user = data.get('user')
    password = data.get('pass')
    server = data.get('server')
    ok, msg = engine.test_imap(user, password, server)
    engine.log(f"IMAP Test: {msg}", 'success' if ok else 'error')
    return jsonify({'status': 'success' if ok else 'error', 'message': msg})

@app.route('/api/smtp_status', methods=['GET'])
def get_smtp_status():
    with engine.lock:
        statuses = getattr(engine, 'smtp_statuses', [])
        return jsonify({'statuses': statuses})

@app.route('/api/test_smtps', methods=['POST'])
def api_test_smtps():
    data = request.json or {}
    test_email = data.get('test_email')
    if data.get('test_use_html_message'):
        test_message = engine.html_body
        test_is_html = engine.is_html
    else:
        test_message = data.get('test_message') or "Test"
        test_is_html = data.get('test_is_html', True)
    engine.stop_flag = False
    Thread(target=engine.test_smtps_async, args=(test_email, test_message, test_is_html), daemon=True).start()
    return jsonify({'status': 'success'})

@app.route('/api/stats_detailed', methods=['GET'])
def stats_detailed():
    return jsonify(engine.get_detailed_stats())

@app.route('/api/targets_action', methods=['POST'])
def targets_action():
    data = request.json
    action = data.get('action')
    table = data.get('table')
    
    with engine.lock:
        target_list = []
        if table == 'sending_right_now':
            target_list = engine.sending_right_now
        elif table == 'email_errors':
            target_list = engine.email_errors
        elif table == 'emails_sent':
            target_list = engine.emails_sent
            
        if action == 'clear':
            target_list.clear()
        elif action == 'put_in_emails':
            for e in target_list:
                if e not in engine.target_emails:
                    engine.target_emails.append(e)
            engine.targets_raw = '\n'.join(engine.target_emails)
            engine.save_config()
            target_list.clear()

    return jsonify({'status': 'success'})

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    host = os.environ.get("HOST", "0.0.0.0")
    print("=======================================")
    print(" KRITOS V2.3 Web Dashboard Starting...")
    print(f" Listening on http://{host}:{port}")
    print(" Wasmer & Docker Ready: PORT=" + str(port))
    print("=======================================")
    app.run(host=host, port=port, threaded=True, debug=False)
