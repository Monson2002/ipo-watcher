import requests


class D1Error(Exception):
    pass


class D1Cursor:
    def __init__(self, rows, rowcount, lastrowid):
        self._rows = rows
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def __iter__(self):
        return iter(self._rows)


class D1Connection:
    """Implements exactly the subset of sqlite3.Connection's interface
    ipo_watcher/db.py calls, backed by Cloudflare D1's REST query API -
    confirmed via a live spike (see docs/superpowers/specs/
    2026-12-13-d1-database-migration-design.md) that D1 supports
    multi-statement calls, PRAGMA table_info, numeric params, and
    dict-keyed row results identically to sqlite3."""

    def __init__(self, account_id, database_id, api_token):
        self._url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/d1/database/{database_id}/query"
        self._headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}

    def _query(self, sql, params=None):
        payload = {"sql": sql}
        if params is not None:
            payload["params"] = list(params)
        response = requests.post(self._url, headers=self._headers, json=payload, timeout=30)
        data = response.json()
        if not data.get("success"):
            raise D1Error(data)
        return data["result"]

    def execute(self, sql, params=None):
        result = self._query(sql, params)
        last = result[-1]
        return D1Cursor(last["results"], last["meta"]["changes"], last["meta"]["last_row_id"])

    def executemany(self, sql, seq_of_params):
        for params in seq_of_params:
            self._query(sql, params)

    def executescript(self, sql):
        self._query(sql)

    def commit(self):
        pass

    def close(self):
        pass
