import urllib.request
import json
import time
import subprocess
import sys
import os
import tempfile

def run_tests_for_dir(repo_dir, port):
    print(f"\n=======================================================")
    print(f"Testing Save Popup Suite in: {repo_dir}")
    print(f"Port: {port}")
    print(f"=======================================================")
    
    server_py = os.path.join(repo_dir, "server.py")
    env = os.environ.copy()
    env["VS_PORT"] = str(port)
    env["VS_HOST"] = "127.0.0.1"
    
    proc = subprocess.Popen([sys.executable, server_py, f"--port={port}"], env=env, cwd=repo_dir)
    try:
        # Wait for server to boot
        base_url = f"http://127.0.0.1:{port}"
        started = False
        for _ in range(20):
            time.sleep(0.5)
            try:
                with urllib.request.urlopen(f"{base_url}/api/save-popup/pending", timeout=1) as resp:
                    if resp.status == 200:
                        started = True
                        break
            except Exception:
                pass
        
        if not started:
            raise RuntimeError(f"Server at {repo_dir} failed to start on port {port}")
            
        print("Server is UP and responsive!")
        
        # Test 1: GET /api/save-popup/pending when empty
        print("\n--- Test 1: Initial GET /api/save-popup/pending (should be empty) ---")
        req = urllib.request.Request(f"{base_url}/api/save-popup/pending")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200, f"Expected 200, got {resp.status}"
            body = json.loads(resp.read().decode("utf-8"))
            print("Response:", body)
            assert body.get("success") is True
            assert body.get("pending") is False
            assert body.get("data") is None
        print("PASS: Empty queue handled correctly.")
        
        # Test 2: POST /api/save-popup/trigger without disk file
        print("\n--- Test 2: POST /api/save-popup/trigger without disk file ---")
        trigger_data = json.dumps({
            "file_name": "Sample_Bill_2026.pdf",
            "client_file_no": "CF-9942",
            "metadata": {"category": "Billing"}
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/api/save-popup/trigger",
            data=trigger_data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200, f"Expected 200, got {resp.status}"
            body = json.loads(resp.read().decode("utf-8"))
            print("Response:", body)
            assert body.get("success") is True
            assert body.get("item", {}).get("file_name") == "Sample_Bill_2026.pdf"
            assert body.get("item", {}).get("client_file_no") == "CF-9942"
        print("PASS: POST /api/save-popup/trigger succeeded.")
        
        # Test 3: GET /api/save-popup/pending (should contain the triggered item)
        print("\n--- Test 3: GET /api/save-popup/pending (should return item) ---")
        req = urllib.request.Request(f"{base_url}/api/save-popup/pending")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200, f"Expected 200, got {resp.status}"
            body = json.loads(resp.read().decode("utf-8"))
            print("Response:", body)
            assert body.get("success") is True
            assert body.get("pending") is True
            assert body.get("data", {}).get("file_name") == "Sample_Bill_2026.pdf"
            assert body.get("data", {}).get("client_file_no") == "CF-9942"
        print("PASS: Queued item retrieved successfully.")
        
        # Test 4: Drain verification - second GET should now be empty
        print("\n--- Test 4: Drain verification - second GET /api/save-popup/pending ---")
        req = urllib.request.Request(f"{base_url}/api/save-popup/pending")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200, f"Expected 200, got {resp.status}"
            body = json.loads(resp.read().decode("utf-8"))
            print("Response:", body)
            assert body.get("success") is True
            assert body.get("pending") is False
            assert body.get("data") is None
        print("PASS: Queue drained cleanly after retrieval.")
        
        # Test 5: Trigger with real file_path on disk
        print("\n--- Test 5: POST /api/save-popup/trigger with file_path on disk ---")
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as tf:
            tf.write(b"Hello World PDF simulation content for 75% popup staging")
            temp_path = tf.name
            
        try:
            temp_name = os.path.basename(temp_path)
            trigger_data = json.dumps({
                "file_path": temp_path,
                "file_name": temp_name,
                "client_file_no": "CL-AUTO-101"
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/api/save-popup/trigger",
                data=trigger_data,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req) as resp:
                assert resp.status == 200, f"Expected 200, got {resp.status}"
                body = json.loads(resp.read().decode("utf-8"))
                print("Response:", body)
                assert body.get("success") is True
                assert body.get("staged") is True
                assert body.get("staged_info", {}).get("original_name") == temp_name or body.get("staged_info", {}).get("name") == temp_name
                
            # Verify pending payload has staged_file info
            req = urllib.request.Request(f"{base_url}/api/save-popup/pending")
            with urllib.request.urlopen(req) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                print("Pending Data with Staged File:", body)
                assert body.get("success") is True
                assert body.get("pending") is True
                assert body.get("data", {}).get("staged_file") is not None
            print("PASS: File on disk correctly staged and handed to popup queue.")
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass

        print(f"\nALL SAVE POPUP TESTS PASSED FOR: {repo_dir}")
        return True
    finally:
        print("Terminating test server...")
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

if __name__ == "__main__":
    t_repo = r"D:\AntiGravity Automation\VS Database 2.0 - Tauri Migration"
    d_repo = r"D:\AntiGravity Automation\VS Desktop App"
    
    ok1 = run_tests_for_dir(t_repo, 8821)
    ok2 = run_tests_for_dir(d_repo, 8822)
    
    if ok1 and ok2:
        print("\n*******************************************************")
        print("ALL VERIFICATIONS COMPLETED SUCCESSFULLY ACROSS BOTH REPOSITORIES!")
        print("*******************************************************")
        sys.exit(0)
    else:
        sys.exit(1)
