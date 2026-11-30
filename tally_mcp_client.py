"""
Tally MCP Client & Connector for VS Database
Communicates via stdio protocol with dhananjay1405/tally-mcp-server (Node.js).
Manages child process lifecycle, protocol handshakes, schema discovery,
response normalization, timeout management, and safe shutdown.
"""

from __future__ import annotations
import os
import sys
import json
import html
import time
import socket
import logging
import threading
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("vs_database.tally_mcp")

class TallyMCPClient:
    _instance: Optional[TallyMCPClient] = None
    _instance_lock = threading.Lock()

    def __init__(self, mcp_server_dir: Optional[Path] = None):
        self.app_root = Path(__file__).resolve().parent
        if mcp_server_dir:
            self.mcp_server_dir = mcp_server_dir
        else:
            # Default to sibling or project tally-mcp-server
            candidates = [
                self.app_root.parent / "tally-mcp-server",
                self.app_root / "tally-mcp-server",
                Path("D:/AntiGravity Automation/tally-mcp-server")
            ]
            self.mcp_server_dir = candidates[0]
            for c in candidates:
                if c.exists() and (c / "dist" / "index.mjs").exists():
                    self.mcp_server_dir = c
                    break

        self.node_executable = "node"
        self.tally_host = (os.environ.get("TALLY_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        try:
            self.tally_port = int(os.environ.get("TALLY_PORT") or "9000")
        except ValueError:
            self.tally_port = 9000
        self.proc: Optional[subprocess.Popen] = None
        self.proc_lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self.msg_id = 0
        self.active_company: Optional[str] = None
        self.discovered_tools: Dict[str, Any] = {}
        self.server_info: Dict[str, Any] = {}
        self.is_initialized = False
        self.last_error: Optional[str] = None
        self._node_check_cache: Optional[Tuple[bool, str]] = None
        self._status_cache: Optional[Dict[str, Any]] = None
        self._status_cache_time: float = 0.0
        self._masters_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    @classmethod
    def get_instance(cls, mcp_server_dir: Optional[Path] = None) -> TallyMCPClient:
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = TallyMCPClient(mcp_server_dir)
            return cls._instance

    def check_node_installed(self) -> Tuple[bool, str]:
        """Checks if Node.js is installed and meets runtime version requirements (cached)."""
        if self._node_check_cache is not None:
            return self._node_check_cache
        try:
            cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            res = subprocess.run([self.node_executable, "--version"], capture_output=True, text=True, timeout=3, creationflags=cflags)
            if res.returncode == 0:
                self._node_check_cache = (True, res.stdout.strip())
                return self._node_check_cache
            self._node_check_cache = (False, "Node.js returned non-zero code.")
            return self._node_check_cache
        except Exception as e:
            self._node_check_cache = (False, f"Node.js not found: {e}")
            return self._node_check_cache

    def check_tally_port_reachable(self, host: Optional[str] = None, port: Optional[int] = None, timeout: float = 0.6) -> bool:
        """Probes TallyPrime XML port (default 9000 or TALLY_PORT) directly for fast pre-flight status."""
        target_host = host or self.tally_host
        target_port = port or self.tally_port
        for attempt in range(2):
            try:
                with socket.create_connection((target_host, target_port), timeout=timeout):
                    return True
            except Exception:
                if attempt == 0:
                    time.sleep(0.05)
        return False

    def find_tally_executable(self) -> Optional[str]:
        """Finds TallyPrime executable on standard Windows install paths."""
        candidates = [
            r"C:\Program Files\TallyPrime\tally.exe",
            r"C:\Program Files\Tally\TallyPrime\tally.exe",
            r"C:\Program Files (x86)\TallyPrime\tally.exe",
            r"C:\TallyPrime\tally.exe",
            r"D:\TallyPrime\tally.exe",
        ]
        for c in candidates:
            if os.path.isfile(c):
                return c
        return None

    def launch_tally(self) -> Dict[str, Any]:
        """Launches TallyPrime if installed on this computer."""
        exe = self.find_tally_executable()
        if not exe:
            return {"ok": False, "error": "TallyPrime executable not found in standard directories"}
        try:
            if sys.platform == "win32":
                os.startfile(exe)
            else:
                cwd = os.path.dirname(exe)
                subprocess.Popen([exe], cwd=cwd)
            return {"ok": True, "message": "Launching TallyPrime..."}
        except Exception as e:
            return {"ok": False, "error": f"Failed to launch TallyPrime: {e}"}

    def get_connection_status(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Returns deep diagnostic connection status without exposing secrets."""
        now = time.time()
        with self._cache_lock:
            if not force_refresh and self._status_cache is not None and (now - self._status_cache_time) < 2.5:
                return dict(self._status_cache)

        node_ok, node_ver = self.check_node_installed()
        entry_exists = (self.mcp_server_dir / "dist" / "index.mjs").exists()
        tally_port_open = self.check_tally_port_reachable()
        tally_exe = self.find_tally_executable()

        status_state = "Not configured"
        recovery_instruction = ""

        if not node_ok:
            status_state = "Node.js unavailable"
            recovery_instruction = "Install Node.js v18+ and ensure 'node' is accessible in PATH."
        elif not entry_exists:
            status_state = "MCP server unavailable"
            recovery_instruction = f"Tally MCP Server build not found at {self.mcp_server_dir / 'dist' / 'index.mjs'}."
        elif not tally_port_open:
            status_state = "Tally not reachable"
            if tally_exe:
                recovery_instruction = "TallyPrime XML server is offline. Click 'Open Tally' or start TallyPrime and ensure XML server is enabled on port 9000."
            else:
                recovery_instruction = "Open TallyPrime and enable XML Server on port 9000 (F1 > Settings > Connectivity > Client/Server configuration)."
        else:
            # Check company
            is_proc_running = False
            with self.proc_lock:
                if not self.proc or self.proc.poll() is not None:
                    try:
                        self.start_process()
                    except Exception as e:
                        self.last_error = str(e)
                is_proc_running = bool(self.proc and self.proc.poll() is None)

            if self.is_initialized:
                if self.active_company:
                    status_state = "Connected and ready"
                    recovery_instruction = f"Connected to TallyPrime. Active Company: {self.active_company}"
                else:
                    status_state = "Tally reachable; no company selected"
                    recovery_instruction = "TallyPrime XML server is responding. Please select an open Company."
            else:
                status_state = "Starting"
                recovery_instruction = "Initializing MCP server connection..."

        if status_state not in ("Connected and ready", "Tally reachable; no company selected", "Starting"):
            with self.proc_lock:
                is_proc_running = bool(self.proc and self.proc.poll() is None)

        res = {
            "status_state": status_state,
            "node_available": node_ok,
            "node_version": node_ver,
            "mcp_server_dir": str(self.mcp_server_dir),
            "mcp_entry_exists": entry_exists,
            "tally_port_open": tally_port_open,
            "tally_installed": bool(tally_exe),
            "tally_exe_path": tally_exe,
            "is_process_running": is_proc_running,
            "is_initialized": self.is_initialized,
            "active_company": self.active_company,
            "tools_count": len(self.discovered_tools),
            "recovery_instruction": recovery_instruction,
            "last_error": self.last_error
        }
        with self._cache_lock:
            self._status_cache = res
            self._status_cache_time = time.time()
        return dict(res)

    @staticmethod
    def _drain_stderr(pipe: Any) -> None:
        """Continuously drains child process stderr so Windows pipe buffers never deadlock Node."""
        try:
            for line in iter(pipe.readline, ""):
                txt = line.strip()
                if txt:
                    logger.debug(f"[tally-mcp stderr] {txt}")
        except Exception:
            pass

    def start_process(self):
        """Starts the MCP server child process and completes initialize handshake."""
        with self.proc_lock:
            if self.proc and self.proc.poll() is None and self.is_initialized:
                return
            if self.proc and self.proc.poll() is None:
                self.terminate()

            entry_point = self.mcp_server_dir / "dist" / "index.mjs"
            if not entry_point.exists():
                raise FileNotFoundError(f"MCP server entry point does not exist: {entry_point}")

            cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            child_env = os.environ.copy()
            child_env["TALLY_HOST"] = self.tally_host
            child_env["TALLY_PORT"] = str(self.tally_port)

            self.proc = subprocess.Popen(
                [self.node_executable, str(entry_point)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(self.mcp_server_dir),
                env=child_env,
                bufsize=1,
                creationflags=cflags
            )
            if self.proc.stderr:
                stderr_thread = threading.Thread(
                    target=self._drain_stderr,
                    args=(self.proc.stderr,),
                    daemon=True,
                    name="TallyMCPSerrDrain"
                )
                stderr_thread.start()

            # Perform MCP initialization handshake
            self.msg_id += 1
            init_req = {
                "jsonrpc": "2.0",
                "id": self.msg_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "VS Database", "version": "1.0.0"}
                }
            }

            resp = self._send_raw(init_req, timeout=10)
            if not resp or "error" in resp:
                err_msg = resp.get("error", {}).get("message", "Unknown initialize error") if resp else "No response"
                self.terminate()
                raise RuntimeError(f"MCP Initialize failed: {err_msg}")

            self.server_info = resp.get("result", {}).get("serverInfo", {})

            # Send initialized notification
            notif = {
                "jsonrpc": "2.0",
                "method": "notifications/initialized"
            }
            if self.proc and self.proc.stdin:
                self.proc.stdin.write(json.dumps(notif) + "\n")
                self.proc.stdin.flush()

            self.is_initialized = True
            self.last_error = None
            self._discover_tools()

    def _discover_tools(self):
        """Fetches and normalizes available tools and input schemas."""
        self.msg_id += 1
        req = {
            "jsonrpc": "2.0",
            "id": self.msg_id,
            "method": "tools/list",
            "params": {}
        }
        resp = self._send_raw(req, timeout=10)
        if resp and "result" in resp:
            tools_list = resp["result"].get("tools", [])
            self.discovered_tools = {t["name"]: t for t in tools_list}
            logger.info(f"Discovered {len(self.discovered_tools)} MCP tools from Tally MCP server")

    def _send_raw(self, msg: dict, timeout: float = 20.0) -> Optional[dict]:
        """Sends a JSON-RPC message over stdin and reads matching response id from stdout."""
        if not self.proc or self.proc.poll() is not None:
            return None

        expected_id = msg.get("id")
        try:
            line = json.dumps(msg) + "\n"
            self.proc.stdin.write(line)
            self.proc.stdin.flush()

            deadline = time.monotonic() + max(float(timeout), 0.1)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.last_error = f"Operation timed out after {timeout}s"
                    # Reset child process on timeout so orphaned stdout reader cannot desync next call
                    self.terminate()
                    return {"error": {"message": f"Operation timed out after {timeout}s"}}

                res = [None]
                proc_stdout = self.proc.stdout
                def _reader():
                    try:
                        res[0] = proc_stdout.readline()
                    except Exception:
                        pass

                t = threading.Thread(target=_reader, daemon=True)
                t.start()
                t.join(remaining)

                if t.is_alive():
                    self.last_error = f"Operation timed out after {timeout}s"
                    self.terminate()
                    return {"error": {"message": f"Operation timed out after {timeout}s"}}
                if res[0] is None or res[0] == "":
                    self.last_error = "MCP server exited unexpectedly"
                    self.terminate()
                    return {"error": {"message": "MCP server exited unexpectedly"}}
                if not res[0].strip():
                    continue

                try:
                    parsed = json.loads(res[0].strip())
                except json.JSONDecodeError:
                    # Skip non-JSON diagnostic noise on stdout if any
                    continue

                # Ignore async notifications or stale mismatched response IDs
                if expected_id is not None and parsed.get("id") != expected_id:
                    logger.warning(f"Ignoring mismatched JSON-RPC response id={parsed.get('id')} expected={expected_id}")
                    continue
                return parsed
        except Exception as e:
            self.last_error = str(e)
            self.terminate()
            return {"error": {"message": str(e)}}

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Dict[str, Any]:
        """Calls an MCP tool and normalizes the response."""
        # Fast pre-flight check for live Tally port 9000
        tally_tools = ("list-master", "chart-of-accounts", "trial-balance", "profit-loss", "balance-sheet", "stock-summary", "ledger-balance", "bills-outstanding", "ledger-account", "stock-item-account", "voucher-journal", "ledger-create-update", "delete-master", "query-collection", "query-database", "set-company")
        if name in tally_tools and not self.check_tally_port_reachable(timeout=0.6):
            return {
                "ok": False,
                "error": "Unable to connect to Tally. Ensure Tally is running and XML server is enabled on port 9000 (Help > Settings > Connectivity > Client/Server configuration)."
            }

        with self.proc_lock:
            if not self.proc or self.proc.poll() is not None or not self.is_initialized:
                try:
                    self.start_process()
                except Exception as e:
                    return {"ok": False, "error": f"Failed to connect to Tally MCP server: {e}"}

            args = dict(arguments) if arguments else {}
            # If targetCompany is omitted and active_company is set, pass targetCompany
            if "targetCompany" not in args and self.active_company:
                args["targetCompany"] = self.active_company

            self.msg_id += 1
            call_req = {
                "jsonrpc": "2.0",
                "id": self.msg_id,
                "method": "tools/call",
                "params": {
                    "name": name,
                    "arguments": args
                }
            }

            raw_resp = self._send_raw(call_req, timeout=timeout)
            if not raw_resp:
                return {"ok": False, "error": "No response from MCP server"}

            if "error" in raw_resp:
                err_msg = raw_resp["error"].get("message", "MCP Tool Error")
                return {"ok": False, "error": err_msg}

            result = raw_resp.get("result", {})
            is_error = result.get("isError", False)
            content_list = result.get("content", [])

            # Extract content text/data
            text_chunks = []
            for item in content_list:
                if item.get("type") == "text":
                    text_chunks.append(item.get("text", ""))

            combined_text = "\n".join(text_chunks).strip()

            # Try to parse JSON from text response if possible
            parsed_data = None
            if combined_text:
                try:
                    parsed_data = json.loads(combined_text)
                except Exception:
                    parsed_data = combined_text

            if is_error:
                error_text = parsed_data if isinstance(parsed_data, str) else str(parsed_data or "Tool execution error")
                return {
                    "ok": False,
                    "error": error_text,
                    "raw_text": combined_text
                }

            return {
                "ok": True,
                "tool": name,
                "data": parsed_data,
                "raw_text": combined_text
            }

    def _query_tally_direct(self, xml_payload: str, timeout: float = 5.0) -> Optional[str]:
        """Directly sends an XML envelope to TallyPrime's HTTP XML server (with 1 transient retry)."""
        import urllib.request
        url = f"http://{self.tally_host}:{self.tally_port}"
        payload_bytes = xml_payload.encode("utf-8")
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                req = urllib.request.Request(
                    url,
                    data=payload_bytes,
                    headers={"Content-Type": "text/xml;charset=utf-8"}
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                    return self._decode_tally_bytes(raw)
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.1)
        if last_exc is not None:
            self.last_error = f"Direct Tally XML query failed: {last_exc}"
            logger.debug(self.last_error)
        return None

    @staticmethod
    def _decode_tally_bytes(raw: bytes) -> str:
        """Cleanly decodes Tally XML responses in UTF-8 or UTF-16LE/BE."""
        if not raw:
            return ""
        if raw.startswith(b"\xff\xfe"):
            return raw.decode("utf-16-le", errors="replace").lstrip("\ufeff")
        if raw.startswith(b"\xfe\xff"):
            return raw.decode("utf-16-be", errors="replace").lstrip("\ufeff")
        if raw.startswith(b"\xef\xbb\xbf"):
            return raw.decode("utf-8-sig", errors="replace")
        # Heuristic for BOM-less UTF-16LE (common from Tally XML server)
        if b"\x00" in raw[:64]:
            try:
                return raw.decode("utf-16-le", errors="strict")
            except UnicodeDecodeError:
                pass
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("utf-16-le", errors="replace")

    def _query_collection_direct(
        self,
        collection: str,
        fields: List[str],
        target_company: Optional[str] = None,
        timeout: int = 8,
        field_exprs: Optional[Dict[str, str]] = None,
    ) -> Optional[List[Dict[str, Any]]]:
        """Fast direct Tally XML TDL query for a collection, avoiding slow MCP cold-starts."""
        import re
        report_name = f"VSColl_{collection}_Rpt"
        form_name = f"VSColl_{collection}_Frm"
        part_name = f"VSColl_{collection}_Prt"
        line_name = f"VSColl_{collection}_Ln"
        coll_name = f"VSColl_{collection}_Col"

        field_names = []
        field_defs = []
        expr_map = field_exprs or {}
        for idx, fld in enumerate(fields):
            fname = f"vs_f_{idx}"
            field_names.append(fname)
            expr = expr_map.get(fld) or f"${fld}"
            field_defs.append(
                f'          <FIELD NAME="{fname}">\n'
                f'            <SET>{expr}</SET>\n'
                f'            <XMLTAG>{html.escape(fld)}</XMLTAG>\n'
                f'          </FIELD>'
            )

        comp_var = f"\n        <SVCURRENTCOMPANY>{html.escape(target_company)}</SVCURRENTCOMPANY>" if target_company else ""
        xml = f"""<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Data</TYPE>
    <ID>{report_name}</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{comp_var}
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <REPORT NAME="{report_name}">
            <FORMS>{form_name}</FORMS>
          </REPORT>
          <FORM NAME="{form_name}">
            <PARTS>{part_name}</PARTS>
            <XMLTAG>DATA</XMLTAG>
          </FORM>
          <PART NAME="{part_name}">
            <LINES>{line_name}</LINES>
            <REPEAT>{line_name} : {coll_name}</REPEAT>
            <SCROLLED>Vertical</SCROLLED>
          </PART>
          <LINE NAME="{line_name}">
            <FIELDS>{",".join(field_names)}</FIELDS>
            <XMLTAG>ROW</XMLTAG>
          </LINE>
{chr(10).join(field_defs)}
          <COLLECTION NAME="{coll_name}">
            <TYPE>{html.escape(collection)}</TYPE>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>"""
        resp = self._query_tally_direct(xml, timeout=timeout)
        if not resp:
            return None
        row_blocks = re.findall(r'<ROW\b[^>]*>(.*?)</ROW>', resp, re.DOTALL | re.IGNORECASE)
        if not row_blocks and "<ROW" not in resp.upper():
            # Empty collection is valid only if DATA envelope returned cleanly
            if "<ENVELOPE" in resp.upper() and "<LINEERROR" not in resp.upper():
                return []
            return None
        rows: List[Dict[str, Any]] = []
        for blk in row_blocks:
            row_obj: Dict[str, Any] = {}
            for fld in fields:
                m = re.search(rf'<{re.escape(fld)}\b[^>]*>(.*?)</{re.escape(fld)}>', blk, re.DOTALL | re.IGNORECASE)
                if m:
                    val = html.unescape(re.sub(r'<[^>]+>', '', m.group(1))).strip()
                    row_obj[fld] = val
                else:
                    row_obj[fld] = ""
            if any(row_obj.values()):
                rows.append(row_obj)
        return rows

    def query_tally_companies_direct(self) -> List[str]:
        """Queries TallyPrime XML server directly for loaded open companies."""
        # 1. TDL-based Company Collection
        xml1 = """<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Data</TYPE>
    <ID>CompanyListReport</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <REPORT NAME="CompanyListReport">
            <FORMS>CompanyListForm</FORMS>
          </REPORT>
          <FORM NAME="CompanyListForm">
            <PARTS>CompanyListPart</PARTS>
            <XMLTAG>DATA</XMLTAG>
          </FORM>
          <PART NAME="CompanyListPart">
            <LINES>CompanyListLine</LINES>
            <REPEAT>CompanyListLine : CompanyCollection</REPEAT>
            <SCROLLED>Vertical</SCROLLED>
          </PART>
          <LINE NAME="CompanyListLine">
            <FIELDS>fld_CompanyName</FIELDS>
            <XMLTAG>ROW</XMLTAG>
          </LINE>
          <FIELD NAME="fld_CompanyName">
            <SET>$Name</SET>
            <XMLTAG>Name</XMLTAG>
          </FIELD>
          <COLLECTION NAME="CompanyCollection">
            <TYPE>Company</TYPE>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>"""
        resp1 = self._query_tally_direct(xml1)
        import re
        companies = []
        if resp1:
            found = re.findall(r'<Name[^>]*>(.*?)</Name>', resp1, re.DOTALL | re.IGNORECASE)
            for name in found:
                clean = html.unescape(re.sub(r'<[^>]+>', '', name)).strip()
                if clean and clean not in companies and not clean.startswith('$$'):
                    companies.append(clean)

        # 2. Fallback: Standard Export Data Report
        if not companies:
            xml2 = """<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>Company</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </DESC>
  </BODY>
</ENVELOPE>"""
            resp2 = self._query_tally_direct(xml2)
            if resp2:
                # Parse both <COMPANY NAME="..."> attributes and <NAME>...</NAME> tags
                found_attrs = re.findall(r'<COMPANY\b[^>]*\bNAME=["\']([^"\']+)["\']', resp2, re.IGNORECASE)
                for name in found_attrs:
                    clean = html.unescape(name).strip()
                    if clean and clean not in companies and not clean.startswith('$$'):
                        companies.append(clean)
                found2 = re.findall(r'<NAME[^>]*>(.*?)</NAME>', resp2, re.DOTALL | re.IGNORECASE)
                for name in found2:
                    clean = html.unescape(re.sub(r'<[^>]+>', '', name)).strip()
                    if clean and clean not in companies and not clean.startswith('$$'):
                        companies.append(clean)

        # 3. Fallback: Query $$CurrentCompany directly
        if not companies:
            xml3 = """<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Data</TYPE>
    <ID>$$CurrentCompany</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </DESC>
  </BODY>
</ENVELOPE>"""
            resp3 = self._query_tally_direct(xml3)
            if resp3:
                found3 = re.findall(r'<(?:CURRENTCOMPANY|COMPANY|NAME)[^>]*>(.*?)</(?:CURRENTCOMPANY|COMPANY|NAME)>', resp3, re.DOTALL | re.IGNORECASE)
                for name in found3:
                    clean = html.unescape(re.sub(r'<[^>]+>', '', name)).strip()
                    if clean and clean not in companies and not clean.startswith('$$') and len(clean) > 1 and '\n' not in clean:
                        companies.append(clean)

        return companies

    def list_companies(self) -> Dict[str, Any]:
        """Lists all companies available in TallyPrime with multi-layer direct XML & MCP fallback."""
        # 1. Fast direct XML check if Tally port is reachable
        if self.check_tally_port_reachable(timeout=0.6):
            direct_companies = self.query_tally_companies_direct()
            if direct_companies:
                if not self.active_company or self.active_company not in direct_companies:
                    self.active_company = direct_companies[0]
                    with self._cache_lock:
                        self._status_cache = None
                        self._status_cache_time = 0.0
                return {"ok": True, "companies": direct_companies, "active_company": self.active_company}

        # 2. Query via MCP server with proper fields schema
        res = self.call_tool("list-master", {"collection": "company", "fields": ["Name", "IsActiveCompany"]}, timeout=15)
        if res.get("ok"):
            data = res.get("data", {})
            companies = []
            if isinstance(data, dict) and "list" in data:
                companies = [c.get("Name", c) if isinstance(c, dict) else str(c) for c in data["list"]]
            elif isinstance(data, list):
                companies = [c.get("Name", c) if isinstance(c, dict) else str(c) for c in data]

            clean_comps = [c.strip() for c in companies if isinstance(c, str) and c.strip()]
            if clean_comps:
                if not self.active_company or self.active_company not in clean_comps:
                    self.active_company = clean_comps[0]
                return {"ok": True, "companies": clean_comps, "active_company": self.active_company}

        # 3. Fallback: try query-collection tool
        res_coll = self.call_tool("query-collection", {"collection": "Company", "fields": ["Name"]}, timeout=10)
        if res_coll.get("ok"):
            table_id = res_coll.get("data", {}).get("tableID")
            if table_id:
                sql_res = self.call_tool("query-database", {"sql": f'SELECT "Name" FROM {table_id}'}, timeout=8)
                if sql_res.get("ok"):
                    rows = sql_res.get("data", [])
                    comps = [r.get("Name") for r in rows if isinstance(r, dict) and r.get("Name")]
                    if comps:
                        if not self.active_company or self.active_company not in comps:
                            self.active_company = comps[0]
                        return {"ok": True, "companies": comps, "active_company": self.active_company}

        return {"ok": True, "companies": [], "active_company": self.active_company, "notice": "No loaded companies found"}

    def set_active_company(self, company_name: str) -> Dict[str, Any]:
        """Sets and verifies active company context in TallyPrime."""
        clean_name = (company_name or "").strip()
        if not clean_name:
            return {"ok": False, "error": "Company name cannot be blank"}

        # First verify company exists in open companies
        comp_res = self.list_companies()
        if comp_res.get("ok"):
            companies = comp_res.get("companies", [])
            names = [c if isinstance(c, str) else c.get("name", c.get("Name", "")) for c in companies]
            if clean_name not in names and companies:
                return {
                    "ok": False,
                    "error": f"Company '{clean_name}' is not currently loaded in Tally. Open companies: {', '.join(names)}"
                }

        # Call set-company tool with companyName schema key
        set_res = self.call_tool("set-company", {"companyName": clean_name})
        if set_res.get("ok"):
            self.active_company = clean_name
            with self._cache_lock:
                self._status_cache = None
                self._status_cache_time = 0.0
            return {"ok": True, "active_company": clean_name}

        return {
            "ok": False,
            "error": set_res.get("error") or f"Failed to set active company to '{clean_name}'"
        }

    def get_company_masters(self, company_name: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
        """Retrieves Ledgers, Groups, and VoucherTypes for the target company via fast direct XML (with MCP fallback)."""
        target = company_name or self.active_company
        cache_key = (target or "__default__").strip().lower()
        now_t = time.time()
        if not force_refresh:
            with self._cache_lock:
                if cache_key in self._masters_cache:
                    ts, cached = self._masters_cache[cache_key]
                    if (now_t - ts) < 15.0:
                        return cached

        if not self.check_tally_port_reachable(timeout=0.6):
            return {
                "ok": False,
                "error": f"TallyPrime XML server is offline on {self.tally_host}:{self.tally_port}.",
                "company": target,
                "ledgers": [],
                "groups": [],
                "voucher_types": [],
                "counts": {"ledgers": 0, "groups": 0, "voucher_types": 0}
            }

        args = {"targetCompany": target} if target else {}

        def _query_coll(collection: str, fields: List[str]) -> Optional[List[Dict[str, Any]]]:
            # Fast path: direct Tally XML TDL query (< 300ms)
            direct_rows = self._query_collection_direct(collection, fields, target_company=target, timeout=8)
            if direct_rows is not None:
                return direct_rows
            try:
                coll_res = self.call_tool("query-collection", {
                    "collection": collection,
                    "fields": fields,
                    **args
                }, timeout=12)
                if coll_res.get("ok"):
                    table_id = coll_res.get("data", {}).get("tableID")
                    if table_id:
                        cols = ", ".join(f'"{f}"' for f in fields)
                        db_res = self.call_tool("query-database", {"sql": f"SELECT {cols} FROM {table_id}"}, timeout=10)
                        if db_res.get("ok") and isinstance(db_res.get("data"), list):
                            rows = []
                            for row in db_res["data"]:
                                if isinstance(row, dict):
                                    clean_row = {
                                        k: (html.unescape(v) if isinstance(v, str) else v)
                                        for k, v in row.items()
                                    }
                                    rows.append(clean_row)
                            return rows
            except Exception as e:
                logger.warning(f"query-collection failed for {collection}: {e}")
            return None

        def extract_list(r):
            if not r.get("ok"): return []
            d = r.get("data", {})
            raw_list = d["list"] if isinstance(d, dict) and "list" in d else (d if isinstance(d, list) else [])
            return [html.unescape(x) if isinstance(x, str) else x for x in raw_list]

        ledgers = _query_coll("Ledger", ["Name", "Parent", "_PrimaryGroup", "ClosingBalance"])
        ledgers_ok = ledgers is not None
        if ledgers is None:
            ledgers_res = self.call_tool("list-master", {**args, "collection": "ledger"}, timeout=12)
            ledgers_ok = bool(ledgers_res.get("ok"))
            ledgers = extract_list(ledgers_res)

        groups = _query_coll("Group", ["Name", "Parent"])
        if groups is None:
            groups_res = self.call_tool("list-master", {**args, "collection": "group"}, timeout=12)
            groups = extract_list(groups_res)

        vch_types = _query_coll("VoucherType", ["Name", "Parent"])
        if vch_types is None:
            vch_types_res = self.call_tool("list-master", {**args, "collection": "vouchertype"}, timeout=12)
            vch_types = extract_list(vch_types_res)

        if not ledgers_ok and not ledgers:
            return {
                "ok": False,
                "error": self.last_error or "Failed to retrieve Tally ledgers (Tally may be busy or company not loaded).",
                "company": target,
                "ledgers": [],
                "groups": groups or [],
                "voucher_types": vch_types or [],
                "counts": {"ledgers": 0, "groups": len(groups or []), "voucher_types": len(vch_types or [])}
            }

        res = {
            "ok": True,
            "company": target,
            "ledgers": ledgers,
            "groups": groups,
            "voucher_types": vch_types,
            "counts": {
                "ledgers": len(ledgers),
                "groups": len(groups),
                "voucher_types": len(vch_types)
            }
        }
        with self._cache_lock:
            self._masters_cache[cache_key] = (time.time(), res)
        return res

    def get_invoice_masters(self, company_name: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
        """Retrieves Ledger (with GSTIN/State), StockItem, Unit, Godown, and VoucherType via fast direct XML."""
        target = company_name or self.active_company
        cache_key = f"inv:{(target or '__default__').strip().lower()}"
        now_t = time.time()
        if not force_refresh:
            with self._cache_lock:
                if cache_key in self._masters_cache:
                    ts, cached = self._masters_cache[cache_key]
                    if (now_t - ts) < 15.0:
                        return cached

        if not self.check_tally_port_reachable(timeout=0.6):
            return {
                "ok": False,
                "error": f"TallyPrime XML server is offline on {self.tally_host}:{self.tally_port}.",
                "company": target,
                "ledgers": [],
                "stock_items": [],
                "units": [],
                "godowns": [],
                "voucher_types": [],
                "counts": {"ledgers": 0, "stock_items": 0, "units": 0, "godowns": 0, "voucher_types": 0}
            }

        ledgers_raw = self._query_collection_direct(
            "Ledger",
            ["Name", "Parent", "_PrimaryGroup", "PartyGSTIN", "GSTRegGSTIN", "StateName", "LedStateName", "CountryName", "Pincode", "IncomeTaxNumber", "GSTRegistrationType"],
            target_company=target,
            timeout=10,
            field_exprs={
                "GSTRegGSTIN": "if $$IsEmpty:$PartyGSTIN then $LedGSTRegDetails[Last].GSTIN else $PartyGSTIN",
                "GSTRegistrationType": "$LedGSTRegDetails[Last].GSTRegistrationType",
            },
        )
        # Normalize GSTIN/State fields cleanly across TallyPrime versions
        if ledgers_raw:
            for lr in ledgers_raw:
                if not lr.get("PartyGSTIN") and lr.get("GSTRegGSTIN"):
                    lr["PartyGSTIN"] = lr["GSTRegGSTIN"]
                if not lr.get("StateName") and lr.get("LedStateName"):
                    lr["StateName"] = lr["LedStateName"]

        stock_raw = self._query_collection_direct(
            "StockItem",
            ["Name", "Parent", "Category", "BaseUnits", "HSNCode", "GSTRate", "Taxability", "TypeOfSupply"],
            target_company=target,
            timeout=10,
            field_exprs={
                "HSNCode": "$InfGSTHSNCode",
                "GSTRate": "$InfGSTIGSTRate",
                "Taxability": "$InfGSTTaxablility",
                "TypeOfSupply": "$GSTMSTTypeofSupply",
            },
        )
        stock_groups_raw = self._query_collection_direct(
            "StockGroup",
            ["Name", "Parent"],
            target_company=target,
            timeout=8,
        )
        stock_cats_raw = self._query_collection_direct(
            "StockCategory",
            ["Name", "Parent"],
            target_company=target,
            timeout=8,
        )
        units_raw = self._query_collection_direct(
            "Unit",
            ["Name"],
            target_company=target,
            timeout=8,
        )
        godowns_raw = self._query_collection_direct(
            "Godown",
            ["Name"],
            target_company=target,
            timeout=8,
        )
        vch_raw = self._query_collection_direct(
            "VoucherType",
            ["Name", "Parent"],
            target_company=target,
            timeout=8,
        )
        comp_raw = self._query_collection_direct(
            "Company",
            ["Name", "StateName", "BooksFrom", "PartyGSTIN", "GSTIN"],
            target_company=target,
            timeout=6,
            field_exprs={"GSTIN": "if $$IsEmpty:$PartyGSTIN then $CompanyGSTIN else $PartyGSTIN"},
        )

        # Do not poison the 15s cache with incomplete/empty lists if Tally failed to respond
        if ledgers_raw is None and stock_raw is None:
            return {
                "ok": False,
                "error": self.last_error or f"Failed to retrieve invoice masters from Tally on {self.tally_host}:{self.tally_port}.",
                "company": target,
                "ledgers": [],
                "stock_items": [],
                "stock_groups": [],
                "stock_categories": [],
                "units": [],
                "godowns": [],
                "voucher_types": [],
                "company_info": {},
                "counts": {"ledgers": 0, "stock_items": 0, "units": 0, "godowns": 0, "voucher_types": 0}
            }

        ledgers = ledgers_raw or []
        stock_items = stock_raw or []
        stock_groups = stock_groups_raw or []
        stock_categories = stock_cats_raw or []
        units = units_raw or []
        godowns = godowns_raw or []
        vch_types = vch_raw or []
        comp_info: Dict[str, Any] = {}
        if comp_raw:
            matched_comp = next(
                (c for c in comp_raw if target and str(c.get("Name") or "").strip().lower() == target.strip().lower()),
                comp_raw[0],
            )
            comp_info = {
                "name": matched_comp.get("Name", target or ""),
                "state": matched_comp.get("StateName", ""),
                "books_from": matched_comp.get("BooksFrom", ""),
                "gstin": matched_comp.get("GSTIN") or matched_comp.get("PartyGSTIN") or "",
            }

        res = {
            "ok": True,
            "company": target,
            "company_info": comp_info,
            "ledgers": ledgers,
            "stock_items": stock_items,
            "stock_groups": stock_groups,
            "stock_categories": stock_categories,
            "units": units,
            "godowns": godowns,
            "voucher_types": vch_types,
            "counts": {
                "ledgers": len(ledgers),
                "stock_items": len(stock_items),
                "stock_groups": len(stock_groups),
                "stock_categories": len(stock_categories),
                "units": len(units),
                "godowns": len(godowns),
                "voucher_types": len(vch_types),
            },
        }
        # Only cache when primary ledger query succeeded
        if ledgers_raw is not None:
            with self._cache_lock:
                self._masters_cache[cache_key] = (time.time(), res)
        return res

    def invalidate_masters_cache(self, company_name: Optional[str] = None) -> None:
        """Clears cached company and invoice masters (for a specific company or all companies)."""
        with self._cache_lock:
            if company_name is None:
                self._masters_cache.clear()
                return
            norm = company_name.strip().lower()
            for prefix in ("", "inv:"):
                self._masters_cache.pop(f"{prefix}{norm}", None)

    def post_tally_import_xml(self, xml_envelope: str, timeout: int = 30) -> Dict[str, Any]:
        """Posts an Import XML envelope to TallyPrime HTTP XML server and parses the response."""
        import re
        import urllib.request
        import urllib.error

        url = f"http://{self.tally_host}:{self.tally_port}"
        try:
            payload_bytes = xml_envelope.encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload_bytes,
                headers={"Content-Type": "text/xml;charset=utf-8"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            decoded = self._decode_tally_bytes(raw)
        except urllib.error.URLError as e:
            reason_str = str(e.reason or e)
            is_to = isinstance(e.reason, TimeoutError) or "timed out" in reason_str.lower()
            return {
                "ok": False,
                "timed_out": is_to,
                "created": 0,
                "altered": 0,
                "errors": 1,
                "exceptions": 0,
                "line_errors": [reason_str],
                "error": f"Tally connection error: {reason_str}",
                "raw_response": "",
            }
        except Exception as e:
            is_to = isinstance(e, TimeoutError) or "timed out" in str(e).lower()
            return {
                "ok": False,
                "timed_out": is_to,
                "created": 0,
                "altered": 0,
                "errors": 1,
                "exceptions": 0,
                "line_errors": [str(e)],
                "error": f"Tally XML post failed: {e}",
                "raw_response": "",
            }

        def _extract_int(tag: str) -> int:
            m = re.search(rf"<{tag}\b[^>]*>\s*(\d+)\s*</{tag}>", decoded, re.IGNORECASE)
            return int(m.group(1)) if m else 0

        created = _extract_int("CREATED")
        altered = _extract_int("ALTERED")
        errors = _extract_int("ERRORS")
        exceptions = _extract_int("EXCEPTIONS")
        line_errors = [
            html.unescape(re.sub(r"<[^>]+>", "", m)).strip()
            for m in re.findall(r"<LINEERROR\b[^>]*>(.*?)</LINEERROR>", decoded, re.DOTALL | re.IGNORECASE)
        ]
        line_errors = [le for le in line_errors if le]

        status_m = re.search(r"<STATUS\b[^>]*>\s*(\d+)\s*</STATUS>", decoded, re.IGNORECASE)
        status_val = int(status_m.group(1)) if status_m else None

        has_error = errors > 0 or exceptions > 0 or len(line_errors) > 0 or status_val == 0
        ok = (not has_error) and (created > 0 or altered > 0 or status_val == 1)

        err_msg = ""
        if not ok:
            if line_errors:
                err_msg = "; ".join(line_errors)
            elif errors > 0 or exceptions > 0:
                err_msg = f"Tally reported {errors} error(s) and {exceptions} exception(s)."
            elif not decoded.strip():
                err_msg = "Empty response from TallyPrime."
            else:
                err_msg = "TallyPrime did not confirm voucher creation."

        return {
            "ok": ok,
            "timed_out": False,
            "created": created,
            "altered": altered,
            "errors": errors,
            "exceptions": exceptions,
            "line_errors": line_errors,
            "error": err_msg,
            "raw_response": decoded,
        }

    def create_or_update_ledger_in_tally(
        self,
        company_name: str,
        ledger_data: Dict[str, Any],
        action: str = "Create",
    ) -> Dict[str, Any]:
        """Creates or updates a Ledger master (Sundry Creditor/Debtor/Tax/Sales/Purchase) in TallyPrime."""
        if not self.check_tally_port_reachable(timeout=0.6):
            return {"ok": False, "error": f"TallyPrime XML server is offline on {self.tally_host}:{self.tally_port}."}

        name = str(ledger_data.get("name") or "").strip()
        if not name:
            return {"ok": False, "error": "Ledger name is required."}
        old_name = str(ledger_data.get("_name") or name).strip()
        act = "Alter" if str(action).strip().lower() == "alter" or ledger_data.get("_name") else "Create"
        parent = str(ledger_data.get("parent") or "Sundry Creditors").strip()
        mailing_name = str(ledger_data.get("mailing_name") or name).strip()
        address = str(ledger_data.get("address") or "").strip()
        state = str(ledger_data.get("state") or "").strip()
        country = str(ledger_data.get("country") or "India").strip() or "India"
        pincode = str(ledger_data.get("pincode") or "").strip()
        gst_reg_type = str(ledger_data.get("gst_registration_type") or ledger_data.get("registrationType") or "").strip()
        gstin = str(ledger_data.get("gstin") or "").strip().upper()
        pan = str(ledger_data.get("pan") or ledger_data.get("income_tax_number") or "").strip().upper()
        if not gst_reg_type:
            gst_reg_type = "Regular" if gstin else "Unregistered/Consumer"
        applicable_from = str(ledger_data.get("applicable_from") or "").strip()
        if not applicable_from or not applicable_from.isdigit():
            from datetime import datetime as _dt
            applicable_from = _dt.now().strftime("%Y0401")

        comp_xml = f"<SVCURRENTCOMPANY>{html.escape(company_name)}</SVCURRENTCOMPANY>" if company_name else ""
        addr_lines = [ln.strip() for ln in address.splitlines() if ln.strip()]
        addr_xml = ""
        if addr_lines:
            addr_items = "".join(f"<ADDRESS>{html.escape(a)}</ADDRESS>" for a in addr_lines)
            addr_xml = f"<ADDRESS.LIST TYPE=\"String\">{addr_items}</ADDRESS.LIST>"

        extra_tags = []
        if ledger_data.get("is_billwise") is not None:
            extra_tags.append(f"<ISBILLWISEON>{'Yes' if ledger_data['is_billwise'] else 'No'}</ISBILLWISEON>")
        if ledger_data.get("opening_balance") not in (None, ""):
            try:
                ob = float(ledger_data["opening_balance"])
                extra_tags.append(f"<OPENINGBALANCE>{ob:.2f}</OPENINGBALANCE>")
            except (TypeError, ValueError):
                pass
        if pan:
            extra_tags.append(f"<INCOMETAXNUMBER>{html.escape(pan)}</INCOMETAXNUMBER>")
        if gstin:
            extra_tags.append(f"<PARTYGSTIN>{html.escape(gstin)}</PARTYGSTIN>")
        if state:
            extra_tags.append(f"<STATENAME>{html.escape(state)}</STATENAME>")
            extra_tags.append(f"<LEDSTATENAME>{html.escape(state)}</LEDSTATENAME>")
        if country:
            extra_tags.append(f"<COUNTRYNAME>{html.escape(country)}</COUNTRYNAME>")
            extra_tags.append(f"<COUNTRYOFRESIDENCE>{html.escape(country)}</COUNTRYOFRESIDENCE>")

        mailing_xml = f"""
            <LEDMAILINGDETAILS.LIST>
              <APPLICABLEFROM>{html.escape(applicable_from)}</APPLICABLEFROM>
              <MAILINGNAME>{html.escape(mailing_name)}</MAILINGNAME>
              {addr_xml}
              <COUNTRY>{html.escape(country)}</COUNTRY>
              {f'<STATE>{html.escape(state)}</STATE>' if state else ''}
              {f'<PINCODE>{html.escape(pincode)}</PINCODE>' if pincode else ''}
            </LEDMAILINGDETAILS.LIST>"""

        gst_xml = f"""
            <LEDGSTREGDETAILS.LIST>
              <APPLICABLEFROM>{html.escape(applicable_from)}</APPLICABLEFROM>
              <GSTREGISTRATIONTYPE>{html.escape(gst_reg_type)}</GSTREGISTRATIONTYPE>
              {f'<PLACEOFSUPPLY>{html.escape(state)}</PLACEOFSUPPLY>' if state else ''}
              {f'<GSTIN>{html.escape(gstin)}</GSTIN>' if gstin else ''}
            </LEDGSTREGDETAILS.LIST>"""

        xml = f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>All Masters</REPORTNAME>
        <STATICVARIABLES>{comp_xml}</STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <LEDGER NAME="{html.escape(old_name)}" ACTION="{act}">
            <NAME.LIST><NAME>{html.escape(name)}</NAME></NAME.LIST>
            <PARENT>{html.escape(parent)}</PARENT>
            {''.join(extra_tags)}
            {mailing_xml}
            {gst_xml}
          </LEDGER>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""

        post_res = self.post_tally_import_xml(xml, timeout=20)
        if post_res.get("ok"):
            self.invalidate_masters_cache(company_name)
            return {"ok": True, "name": name, "parent": parent, "action": act}
        return {"ok": False, "error": post_res.get("error") or "Failed to create ledger in Tally."}

    def query_existing_vouchers(self, company_name: Optional[str] = None) -> Optional[List[Dict[str, Any]]]:
        """Queries lightweight Voucher headers from TallyPrime to prevent duplicate voucher posting."""
        target = company_name or self.active_company
        if not self.check_tally_port_reachable(timeout=0.5):
            return None
        return self._query_collection_direct(
            "Voucher",
            ["VoucherNumber", "Reference", "VoucherTypeName", "PartyLedgerName", "Date"],
            target_company=target,
            timeout=8,
        )

    def get_bank_ledgers(self, company_name: Optional[str] = None) -> List[str]:
        """Retrieves list of bank ledgers nested under Bank Accounts / OD / OCC or matching bank names."""
        target = company_name or self.active_company
        if not self.check_tally_port_reachable(timeout=0.35):
            return []

        bank_groups = {"bank accounts", "bank occ a/c", "bank od a/c"}

        # 1. Fast path: scan cached/direct company masters first (avoids 20s+ MCP cold start)
        try:
            masters = self.get_company_masters(target)
            all_ledgers = masters.get("ledgers", [])
            group_matched = []
            substring_matched = []
            for l in all_ledgers:
                if isinstance(l, dict):
                    name = html.unescape(str(l.get("Name") or l.get("name") or "")).strip()
                    parent = str(l.get("Parent") or l.get("parent") or "").strip().lower()
                    primary = str(l.get("_PrimaryGroup") or l.get("primary_group") or "").strip().lower()
                    if not name:
                        continue
                    if parent in bank_groups or primary in bank_groups:
                        group_matched.append(name)
                        continue
                else:
                    name = html.unescape(str(l)).strip()
                    if not name:
                        continue
                n_low = name.lower()
                if "bank" in n_low or any(k in n_low for k in ("sbi", "hdfc", "icici", "axis", "kotak", "pnb", "bob", "canara", "current a/c", "od a/c")):
                    substring_matched.append(name)
            if group_matched:
                return group_matched
            if substring_matched:
                return substring_matched
        except Exception as e:
            logger.warning(f"Direct/master bank ledger scan failed: {e}")

        return []

    def get_ledger_balance(self, ledger_name: str, to_date: str, target_company: Optional[str] = None) -> Dict[str, Any]:
        """Queries Tally closing ledger balance for a given ledger and date."""
        target = target_company or self.active_company
        args = {
            "ledgerName": ledger_name,
            "toDate": to_date
        }
        if target:
            args["targetCompany"] = target

        res = self.call_tool("ledger-balance", args, timeout=15)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error", "Failed to retrieve ledger balance")}
        data = res.get("data", {})
        if isinstance(data, dict) and "amount" in data:
            return {"ok": True, "amount": float(data["amount"]), "company": target, "ledger": ledger_name}
        return {"ok": True, "amount": 0.0, "company": target, "ledger": ledger_name, "raw": data}

    def terminate(self):
        """Safely terminates child process and clears resources."""
        with self.proc_lock:
            if self.proc:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=2)
                except Exception:
                    try:
                        self.proc.kill()
                        self.proc.wait(timeout=1)
                    except Exception:
                        pass
                try:
                    if self.proc.stdin:
                        self.proc.stdin.close()
                    if self.proc.stdout:
                        self.proc.stdout.close()
                    if self.proc.stderr:
                        self.proc.stderr.close()
                except Exception:
                    pass
                self.proc = None
            self.is_initialized = False
