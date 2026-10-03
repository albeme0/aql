# Jupiter url 
http://localhost:8888/lab/tree/adl-alb.ipynb 

# Run commands
Bash
# 1. Update your local database cache
uv run src/ingest.py

# 2. Execute the asset rebalancing backtest models
uv run src/strategies/avem_grid.py

# 3. Execute the multi-core statistical pairs screener
uv run src/strategies/pairs_arb.py

# 4. Execute the multi-core statistical pairs screener
uv run src/strategies/options_vol.py

# 5. Execute the multi-core statistical pairs screener
uv run src/strategies/covered_call_d15_dte45.py

# 6. Execute the main workflow runner
uv run main.py

# 7. Run the Streamlit dashboard
uv run streamlit run app.py

# To find active Jupyter Notebook servers or notebook kernels on macOS, you can use any of the following terminal commands:

# 1. Show Active Jupyter Kernels (Specific Notebook Runs)
This lists any running notebook kernel backends (the Python execution processes), which are usually what hold files like databases locked:
bash
ps aux | grep ipykernel

What to look for: Processes running ipykernel_launcher. You can locate the PID (Process ID) in the second column to kill it if needed.

# 2. Show Active Jupyter Servers (Notebook/Lab Dashboards)
If you have jupyter installed in your path or active virtual environment, this command lists all running Jupyter server processes, their URLs, and tokens:
bash
jupyter server list
(Or, for older Jupyter Notebook versions: jupyter notebook list)

# 3. Detect What Process is Specifically Locking the Database
If you just want to know exactly what process is holding a lock on your DuckDB file (whether it's Jupyter, Python, or another tool):

bash
lsof aql.duckdb
What this does: lsof (List Open Files) returns the process name, PID, and owner of whatever program is currently using the file.

# 4 to kill PID 
If the notebook is hung or you can't find where it's running, you can kill the process using its PID (37662) in your terminal:

bash
kill 37662
If it doesn't close, force kill it:

bash
kill -9 37662