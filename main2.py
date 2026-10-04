import sys
import os
import subprocess
import time
import yaml

# Ensure the root directory and src directory are in the Python search path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(BASE_DIR)
sys.path.append(os.path.join(BASE_DIR, "src"))

from ingest import run_upsert_pipeline

def release_duckdb_locks(db_path):
    """Detect and terminate any background processes holding locks on the DuckDB file."""
    if not os.path.exists(db_path):
        return
    try:
        res = subprocess.run(["lsof", "-t", db_path], capture_output=True, text=True)
        pids = [p.strip() for p in res.stdout.strip().split("\n") if p.strip()]
        my_pid = str(os.getpid())
        conflicting_pids = [p for p in pids if p and p != my_pid]
        
        if conflicting_pids:
            print(f"⚠️ Found {len(conflicting_pids)} process(es) locking '{db_path}': PIDs {conflicting_pids}")
            for pid in conflicting_pids:
                try:
                    cmd_info = subprocess.run(["ps", "-p", pid, "-o", "command="], capture_output=True, text=True).stdout.strip()
                    print(f"   Closing conflicting process PID {pid} ({cmd_info[:60]}...)...")
                    os.kill(int(pid), 9)
                except Exception as e:
                    print(f"   Could not terminate PID {pid}: {e}")
            time.sleep(0.5)
            print("   Database lock cleared successfully.")
    except Exception as e:
        print(f"   Note: lock check skipped: {e}")

def main(config_path="config.yaml"):
    print("==================================================")
    print("      ALB QUANT LAB (AQL) - SYNC & DASHBOARD      ")
    print("==================================================")
    
    # Read db_path from config
    try:
        with open(config_path, "r") as f:
            cfg = yaml.safe_load(f)
        db_path = cfg.get("database", {}).get("path", "aql.duckdb")
    except Exception:
        db_path = "aql.duckdb"

    # Pre-check: Ensure no dangling processes hold a lock on duckdb
    release_duckdb_locks(db_path)
    
#    # 1. Update prices & sync database
#    print("\n[STEP 1] Updating stock prices and database...")
#    run_upsert_pipeline(config_path)
#    print("✅ Stock prices updated successfully.")
    
    # 2. Launch Streamlit Dashboard
    app_path = os.path.join(BASE_DIR, "app2.py")
    print(f"\n[STEP 2] Launching Streamlit Dashboard ({app_path})...\n")
    
    cmd = [sys.executable, "-m", "streamlit", "run", app_path]
    try:
        subprocess.run(cmd)
    except KeyboardInterrupt:
        print("\n👋 Streamlit dashboard stopped.")

if __name__ == "__main__":
    main()
