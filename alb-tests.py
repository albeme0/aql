import duckdb
# Connect in read-only mode to prevent write locks
con = duckdb.connect("aql.duckdb", read_only=True)
# Fetch as a Polars DataFrame (which is used in this codebase)
df = con.execute("SELECT * FROM daily_prices LIMIT 10").pl()
print(df)
con.close()