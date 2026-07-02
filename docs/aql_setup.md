# Bash

# DONE as part of M1Max set up in alb_repos 
# 1. Install uv package manager if missing
# brew install uv

# Step 1. Instantiate repository structure
mkdir -p aql/src/strategies aql/logs
cd aql

# 3. Initialize Python project structure & virtual environment
uv init --app
uv venv --python 3.11
source .venv/bin/activate

# 4. Bind native high-speed data & quant science dependencies
uv add numpy pandas polars scipy statsmodels plotly duckdb yfinance pyyaml

# 5. Initialize git tree
git init