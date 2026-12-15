"""pgf-monitor kernel readings, measured inside OSO from the public registry.

Each run reads registry/*.yaml from filecoin-project/pgf-monitor (main) and measures every
function it declares, the way `fpm observe` does, without a per-metric OSO ingestion:

- http-json: send only the declared request (base_url + query, method, params, data_selector,
  one page) to a host that is on registry/_allowlist.txt; flatten the response the way dlt does;
  then run the registry's transform SQL in Trino over that one table, bound as `raw`, or apply
  its extract spec (a port of fpm.reduce.derive_observed).
- oso-sql: run the registry's SELECT over tables on registry/_sql_allowlist.txt.

The guard stays structural. The SQL checks mirror fpm.transform.validate (one SELECT, one
column, only `raw` or only allowlisted tables, only our bind tokens), and context.query can
read only the tables in depends_on: allowlisted public tables that an oso-sql metric reads.
A registry PR is the only way to change what is measured. One row per
(poll_slot, team, function_id); a failed function is a row with an error, never a failed run.

Release forwards-only only, and add new columns last: this table cannot be rebuilt from the past.
"""

import asyncio
import json
import math
import random
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode, urlparse

import oso
import pyarrow as pa

REPO = "filecoin-project/pgf-monitor"
REF = "main"
GITHUB_API = "https://api.github.com"
REGISTRY_SECRET = "GH_API_TOKEN"
MAX_ATTEMPTS = 3
FETCH_TIMEOUT_S = 60
MAX_PARALLEL = 8
MAX_VALUES_ROWS = 20000
CADENCE_DAYS = {"daily": 1, "weekly": 7, "monthly": 30}
BIND_TOKENS = ["window_start", "window_end", "now", "window_start_tz", "window_end_tz", "now_tz"]
RECORD_KEYS = ["data", "items", "results", "entries", "records", "rows", "entities", "payload", "content", "objects", "values"]
NON_RECORD_KEYS = ["meta", "metadata", "pagination", "links", "extras", "headers"]
ISO_TS = r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|z|[+-]\d{2}(:?\d{2})?)?$"
SQL_TOKEN = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/|:[A-Za-z_]+|[A-Za-z_][A-Za-z0-9_$]*(?:\s*\.\s*[A-Za-z_][A-Za-z0-9_$]*)*|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\S"


# --- registry YAML: the subset the registry uses, checked against PyYAML in tests -----------


def _strip_comment(line: str) -> str:
    out = []
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            out.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "'\"" and (i == 0 or line[i - 1] in " \t[{,:-"):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _scalar(text: str) -> Any:
    t = text.strip()
    if t == "":
        return None
    if t[0] == '"' and t[-1] == '"' and len(t) >= 2:
        return json.loads(t)
    if t[0] == "'" and t[-1] == "'" and len(t) >= 2:
        return t[1:-1].replace("''", "'")
    if t in ("~", "null", "Null", "NULL"):
        return None
    if t in ("true", "True", "TRUE", "yes", "Yes", "on", "On"):
        return True
    if t in ("false", "False", "FALSE", "no", "No", "off", "Off"):
        return False
    if re.match(r"^[-+]?(0|[1-9][0-9_]*)$", t):
        return int(t.replace("_", ""))
    if re.match(r"^[-+]?([0-9][0-9_]*)?\.[0-9_]*([eE][-+][0-9]+)?$", t) and re.search(r"[0-9]", t):
        return float(t.replace("_", ""))
    return t


def _flow(text: str, pos: int) -> tuple[Any, int]:
    """Parse one flow node ({...}, [...] or a scalar) starting at text[pos]."""
    while pos < len(text) and text[pos] == " ":
        pos += 1
    if text[pos] == "{":
        out: dict[str, Any] = {}
        pos += 1
        while True:
            while text[pos] in " ,":
                pos += 1
            if text[pos] == "}":
                return out, pos + 1
            key, pos = _flow_scalar(text, pos, ":")
            pos += 1
            value, pos = _flow(text, pos)
            out[str(key)] = value
    if text[pos] == "[":
        items: list[Any] = []
        pos += 1
        while True:
            while text[pos] in " ,":
                pos += 1
            if text[pos] == "]":
                return items, pos + 1
            value, pos = _flow(text, pos)
            items.append(value)
    return _flow_scalar(text, pos, ",]}")


def _flow_scalar(text: str, pos: int, stops: str) -> tuple[Any, int]:
    while text[pos] == " ":
        pos += 1
    if text[pos] in "'\"":
        quote = text[pos]
        end = pos + 1
        while True:
            end = text.index(quote, end)
            if quote == "'" and end + 1 < len(text) and text[end + 1] == "'":
                end += 2
                continue
            if quote == '"' and text[end - 1] == "\\":
                end += 1
                continue
            break
        return _scalar(text[pos : end + 1]), end + 1
    end = pos
    while end < len(text) and text[end] not in stops:
        if text[end] == ":" and ":" in stops and (end + 1 >= len(text) or text[end + 1] == " "):
            break
        end += 1
    return _scalar(text[pos:end]), end


def _value(text: str) -> Any:
    t = text.strip()
    if t.startswith("{") or t.startswith("["):
        value, end = _flow(t, 0)
        if t[end:].strip():
            raise ValueError("unsupported YAML after a flow collection: " + t)
        return value
    if t.startswith("&") or t.startswith("*") or t.startswith("!"):
        raise ValueError("unsupported YAML anchor, alias or tag: " + t)
    return _scalar(t)


def _split_key(text: str) -> Optional[tuple[str, str]]:
    m = re.match(r"^('(?:[^']|'')*'|\"[^\"]*\"|[^'\"#:][^:#]*?|[^'\"#:]):(\s+|$)(.*)$", text)
    if not m:
        return None
    return str(_scalar(m.group(1))), m.group(3)


def parse_yaml(text: str) -> Any:
    raw = text.split("\n")
    lines: list[tuple[int, str, int]] = []
    for idx, line in enumerate(raw):
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise ValueError("tab indentation is not supported")
        body = _strip_comment(line)
        if body.strip() and body.strip() != "---":
            lines.append((len(body) - len(body.lstrip()), body.strip(), idx))
    value, pos = _block(lines, 0, 0 if not lines else lines[0][0], raw)
    if pos != len(lines):
        raise ValueError("could not parse YAML near line " + str(lines[pos][2] + 1))
    return value


def _literal(raw: list[str], start_idx: int, parent_indent: int, style: str) -> tuple[str, int]:
    body: list[str] = []
    indent = -1
    idx = start_idx + 1
    while idx < len(raw):
        line = raw[idx]
        if line.strip() == "":
            body.append("")
            idx += 1
            continue
        cur = len(line) - len(line.lstrip())
        if cur <= parent_indent:
            break
        if indent < 0:
            indent = cur
        body.append(line[indent:])
        idx += 1
    while body and body[-1] == "":
        body.pop()
    if style.startswith(">"):
        text = " ".join(body)
    else:
        text = "\n".join(body)
    if not style.endswith("-"):
        text += "\n"
    return text, idx


def _skip_to(lines: list[tuple[int, str, int]], pos: int, raw_idx: int) -> int:
    while pos < len(lines) and lines[pos][2] < raw_idx:
        pos += 1
    return pos


def _block(lines: list[tuple[int, str, int]], pos: int, indent: int, raw: list[str]) -> tuple[Any, int]:
    if pos >= len(lines):
        return None, pos
    if lines[pos][1].startswith("- ") or lines[pos][1] == "-":
        seq: list[Any] = []
        while pos < len(lines) and lines[pos][0] == indent and (lines[pos][1].startswith("- ") or lines[pos][1] == "-"):
            rest = lines[pos][1][2:].strip() if lines[pos][1] != "-" else ""
            item_indent = indent + 2
            if rest == "":
                if pos + 1 < len(lines) and lines[pos + 1][0] > indent:
                    item, pos = _block(lines, pos + 1, lines[pos + 1][0], raw)
                else:
                    item, pos = None, pos + 1
            elif _split_key(rest) is not None and not rest.startswith(("{", "[", "'", '"')):
                inner = lines[pos][1].index(rest) + indent
                lines[pos] = (inner, rest, lines[pos][2])
                item, pos = _block(lines, pos, inner, raw)
            else:
                item, pos = _value(rest), pos + 1
            del item_indent
            seq.append(item)
        return seq, pos
    mapping: dict[str, Any] = {}
    while pos < len(lines) and lines[pos][0] == indent:
        split = _split_key(lines[pos][1])
        if split is None:
            raise ValueError("expected a mapping key at line " + str(lines[pos][2] + 1))
        key, rest = split
        if re.match(r"^[|>][-+]?$", rest.strip()):
            text, next_idx = _literal(raw, lines[pos][2], indent, rest.strip())
            mapping[key] = text
            pos = _skip_to(lines, pos + 1, next_idx)
        elif rest.strip() == "":
            if pos + 1 < len(lines) and lines[pos + 1][0] > indent:
                mapping[key], pos = _block(lines, pos + 1, lines[pos + 1][0], raw)
            elif pos + 1 < len(lines) and lines[pos + 1][0] == indent and lines[pos + 1][1].startswith("- "):
                mapping[key], pos = _block(lines, pos + 1, indent, raw)
            else:
                mapping[key], pos = None, pos + 1
        else:
            mapping[key] = _value(rest)
            pos += 1
    if pos < len(lines) and lines[pos][0] > indent:
        raise ValueError("unexpected indentation at line " + str(lines[pos][2] + 1))
    return mapping, pos


# --- request and response, the way fpm.provision + dlt rest_api do it -------------------------


def _jsonpath(body: Any, selector: str) -> Any:
    if selector in ("", "$"):
        return body
    cur = body
    for part in selector.lstrip("$").lstrip(".").split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _find_all_lists(obj: dict[str, Any], path: list[str], found: list[tuple[list[str], Any]]) -> None:
    if len(path) > 2:
        return
    for key, value in obj.items():
        if isinstance(value, list):
            found.append((path + [key], value))
        elif isinstance(value, dict):
            _find_all_lists(value, path + [key], found)


def _auto_records(body: Any) -> Any:
    """dlt's find_response_page_data: the record list it picks when no selector is given."""
    if not isinstance(body, dict):
        return body
    found: list[tuple[list[str], Any]] = []
    _find_all_lists(body, [], found)
    if not found:
        return body
    for path, value in found:
        if path[-1] in RECORD_KEYS and path[-1] not in NON_RECORD_KEYS:
            return value
    return found[0][1]


def _snake(name: str) -> str:
    """dlt's snake_case naming convention for one identifier."""
    ident = name.strip()
    ident = re.sub(r"[^a-zA-Z0-9_]", "_", ident.replace("+", "x").replace("*", "x").replace("@", "a").replace("-", "_"))
    ident = re.sub(r"([^_])([A-Z][a-z]+)", r"\1_\2", ident)
    ident = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", ident).lower()
    if re.match(r"^\d", ident):
        ident = "_" + ident
    stripped = ident.rstrip("_")
    ident = stripped + "x" * (len(ident) - len(stripped))
    ident = re.sub(r"__+", "__", ident) if "___" in ident else ident
    return ident


def _flatten(record: Any, prefix: str, out: dict[str, Any]) -> None:
    for key, value in record.items():
        col = (prefix + "__" if prefix else "") + _snake(str(key))
        if isinstance(value, dict):
            _flatten(value, col, out)
        elif isinstance(value, list):
            continue  # dlt moves nested arrays into child tables the transform cannot reach
        else:
            out[col] = value


def _typed(value: Any) -> tuple[str, Any]:
    if isinstance(value, bool):
        return "boolean", value
    if isinstance(value, int):
        if -(2**63) <= value < 2**63:
            return "bigint", value
        return "decimal", value
    if isinstance(value, float):
        return "double", value
    if isinstance(value, str) and re.match(ISO_TS, value):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return "timestamp", parsed.astimezone(timezone.utc)
        except ValueError:
            return "varchar", value
    return "varchar", str(value)


def to_rows(body: Any, selector: Optional[str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The parent-table rows and column types dlt would land for this response."""
    data = _jsonpath(body, selector) if selector is not None else _auto_records(body)
    if data is None:
        return [], {}
    records = data if isinstance(data, list) else [data]
    rows: list[dict[str, Any]] = []
    types: dict[str, str] = {}
    for record in records:
        flat: dict[str, Any] = {}
        if isinstance(record, dict):
            _flatten(record, "", flat)
        elif record is not None:
            flat["value"] = record
        row: dict[str, Any] = {}
        for col, value in flat.items():
            if value is None:
                continue
            kind, typed = _typed(value)
            known = types.get(col)
            if known is None:
                types[col] = kind
            elif known != kind:
                if {known, kind} == {"bigint", "double"}:
                    types[col] = "double"
                elif known == "timestamp" and kind == "varchar":
                    continue  # dlt puts a non-matching value in a variant column
                elif known == "varchar":
                    typed = str(value)
                else:
                    continue
            row[col] = typed
        rows.append(row)
    return rows, types


# --- SQL checks and binding (mirrors fpm.transform.validate) -----------------------------------


def _tokens(sql: str) -> list[str]:
    return [t for t in re.findall(SQL_TOKEN, sql, flags=re.S) if not t.startswith("--") and not t.startswith("/*")]


def _check_select(sql: str) -> list[str]:
    toks = _tokens(sql.strip().rstrip(";"))
    if not toks or toks[0].upper() != "SELECT":
        raise ValueError("only a single SELECT is allowed")
    upper = [t.upper() for t in toks]
    if ";" in toks:
        raise ValueError("expected exactly one statement")
    for word in ("WITH", "INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "GRANT", "CALL", "EXECUTE", "PREPARE", "SET", "USE", "SHOW", "DESCRIBE", "EXPLAIN", "TABLE", "UNNEST", "LATERAL"):
        if word in upper:
            raise ValueError("keyword " + word + " is not allowed")
    depth = 0
    for i, tok in enumerate(toks):
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0 and tok.upper() == "FROM":
            break
        elif depth == 0 and tok == "," and i > 0:
            raise ValueError("transform must select exactly one column (the metric)")
        elif depth == 0 and tok == "*" and toks[i - 1].upper() in ("SELECT", "DISTINCT"):
            raise ValueError("`SELECT *` is not a single scalar")
    for tok in toks:
        if tok.startswith(":") and tok[1:] not in BIND_TOKENS:
            raise ValueError("unknown bind token " + tok)
    return toks


def _table_refs(toks: list[str]) -> list[str]:
    refs = []
    for i, tok in enumerate(toks[:-1]):
        if tok.upper() in ("FROM", "JOIN") and toks[i + 1] != "(":
            refs.append(re.sub(r"\s+", "", toks[i + 1]).lower())
        if tok == "," and any(t.upper() == "FROM" for t in toks[:i]) and toks[i + 1] != "(" and re.match(r"^[A-Za-z_]", toks[i + 1]):
            j = i - 1
            depth = 0
            while j >= 0:
                if toks[j] == ")":
                    depth += 1
                elif toks[j] == "(":
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0 and toks[j].upper() in ("FROM", "SELECT", "WHERE", "GROUP", "ORDER", "ON", "HAVING", "BY"):
                    break
                j -= 1
            if j >= 0 and toks[j].upper() == "FROM":
                refs.append(re.sub(r"\s+", "", toks[i + 1]).lower())
    return refs


def check_transform(sql: str) -> None:
    refs = _table_refs(_check_select(sql))
    if not refs or any(r != "raw" for r in refs):
        raise ValueError("transform may reference only the bound `raw` table; found " + ",".join(sorted(set(refs))))


def check_warehouse(sql: str, allowed: list[str]) -> list[str]:
    refs = _table_refs(_check_select(sql))
    if not refs:
        raise ValueError("warehouse SQL must reference at least one table")
    bad = [r for r in refs if len(r.split(".")) != 3 or '"' in r]
    if bad:
        raise ValueError("every table must be fully qualified as catalog.schema.table; found " + ",".join(bad))
    foreign = sorted(set(refs) - set(a.lower() for a in allowed))
    if foreign:
        raise ValueError("table(s) not on registry/_sql_allowlist.txt: " + ",".join(foreign))
    return sorted(set(refs))


def _literal_ts(stamp: datetime, tz: bool) -> str:
    text = stamp.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if tz:
        return "CAST('" + text + " +00:00' AS TIMESTAMP WITH TIME ZONE)"
    return "CAST('" + text + "' AS TIMESTAMP)"


def bind(sql: str, window_start: datetime, window_end: datetime, now: datetime) -> str:
    values = {"window_start": window_start, "window_end": window_end, "now": now}

    def sub(match: Any) -> str:
        tok = match.group(0)
        if not tok.startswith(":"):
            return tok
        name = tok[1:]
        if name not in BIND_TOKENS:
            return tok
        base = name[:-3] if name.endswith("_tz") else name
        return _literal_ts(values[base], name.endswith("_tz"))

    return re.sub(r"'(?:[^']|'')*'|:[A-Za-z_]+", sub, sql.strip().rstrip(";"))


def _sql_value(kind: str, value: Any) -> str:
    if value is None:
        return "CAST(NULL AS " + {"timestamp": "TIMESTAMP(6) WITH TIME ZONE", "decimal": "DECIMAL(38,0)"}.get(kind, kind.upper()) + ")"
    if kind == "boolean":
        return "TRUE" if value else "FALSE"
    if kind == "bigint":
        return "CAST(" + str(int(value)) + " AS BIGINT)"
    if kind == "decimal":
        return "CAST('" + str(int(value)) + "' AS DECIMAL(38,0))"
    if kind == "double":
        if math.isnan(value):
            return "nan()"
        if math.isinf(value):
            return "infinity()" if value > 0 else "-infinity()"
        return "CAST(" + repr(float(value)) + " AS DOUBLE)"
    if kind == "timestamp":
        return "CAST('" + value.strftime("%Y-%m-%d %H:%M:%S.%f") + " +00:00' AS TIMESTAMP(6) WITH TIME ZONE)"
    return "'" + str(value).replace("'", "''") + "'"


def raw_cte(sql: str, rows: list[dict[str, Any]], types: dict[str, str]) -> str:
    """Prefix the transform with `WITH raw(...) AS (VALUES ...)`, holding only the columns it names."""
    words = set(t.lower() for t in _tokens(sql) if re.match(r"^[A-Za-z_]", t))
    words |= set(t.strip('"').lower() for t in _tokens(sql) if t.startswith('"'))
    cols = [c for c in types if c in words]
    header = ["_row"] + cols
    if not rows:
        values = ["(" + ", ".join(["CAST(NULL AS BIGINT)"] + [_sql_value(types[c], None) for c in cols]) + ")"]
        body = "SELECT * FROM (VALUES " + values[0] + ") AS t(" + ", ".join(header) + ") WHERE false"
    else:
        values = []
        for i, row in enumerate(rows):
            cells = ["CAST(" + str(i) + " AS BIGINT)"] + [_sql_value(types[c], row.get(c)) for c in cols]
            values.append("(" + ", ".join(cells) + ")")
        body = "VALUES " + ", ".join(values)
    names = ", ".join('"' + h + '"' for h in header)
    return "WITH raw (" + names + ") AS (" + body + ") " + sql.strip().rstrip(";")


# --- extract: port of fpm.reduce -----------------------------------------------------------


def _to_epoch(value: Any, cast: Optional[str]) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    if cast == "date" and not isinstance(value, (int, float)):
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    return float(value)


def _sort_key(value: Any) -> Any:
    return value.timestamp() if isinstance(value, datetime) else value


def derive_observed(rows: list[dict[str, Any]], extract: dict[str, Any], reference: datetime) -> Optional[float]:
    col = str(extract.get("column"))
    reduce = extract.get("reduce", "single")
    derive = extract.get("derive", "value")
    cast = extract.get("cast")
    ts = extract.get("timestamp_column")
    if derive == "value" and reduce == "null_ratio":
        if not rows:
            return None
        return sum(1 for r in rows if r.get(col) is None) / len(rows)
    present = [r for r in rows if r.get(col) is not None]
    if not present:
        return None
    row: Optional[dict[str, Any]] = None
    if reduce == "single":
        if len(present) != 1:
            return None
        row = present[0]
    elif reduce == "latest":
        if not ts or any(ts not in r for r in present):
            return None
        row = max(present, key=lambda r: _sort_key(r[str(ts)]))
    if derive == "value":
        if row is not None:
            return _to_epoch(row[col], None) if isinstance(row[col], datetime) else float(row[col])
        values = [float(r[col]) for r in present]
        if reduce == "avg":
            return sum(values) / len(values)
        if reduce == "min":
            return min(values)
        if reduce == "max":
            return max(values)
        return None
    if row is None:
        return None
    if derive == "diff":
        col2 = extract.get("column2")
        if not col2 or row.get(str(col2)) is None:
            return None
        return _to_epoch(row[col], cast) - _to_epoch(row[str(col2)], cast)
    if derive in ("age_seconds", "age_days"):
        age = reference.timestamp() - _to_epoch(row[col], cast)
        return age / 86400 if derive == "age_days" else age
    return None


# --- I/O -----------------------------------------------------------------------------------


async def _fetch(context: oso.AsyncContext, gate: asyncio.Semaphore, req: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"status": None, "body": None, "error": None, "attempts": 0, "at": None}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        result["attempts"] = attempt
        retry = False
        try:
            async with gate:
                res = await context.fetch(req["url"], method=req["method"], headers=req["headers"], body=req["body"], timeout=FETCH_TIMEOUT_S)
                text = res.text()
            result["at"] = datetime.now(timezone.utc)
            result["status"] = res.status
            if 200 <= res.status < 300:
                try:
                    stripped = str(text).lstrip()
                    result["body"] = json.JSONDecoder().raw_decode(stripped)[0]
                    result["error"] = None
                    return result
                except ValueError as exc:
                    result["error"] = ("invalid JSON: " + str(exc))[:400]
                    return result
            result["error"] = ("HTTP " + str(res.status) + ": " + str(text)[:200])
            retry = res.status == 429 or res.status >= 500
        except Exception as exc:  # transport errors and timeouts are retried
            result["error"] = (type(exc).__name__ + ": " + str(exc))[:400]
            retry = True
        if not retry or attempt == MAX_ATTEMPTS:
            return result
        await asyncio.sleep(2 ** attempt + random.uniform(0, 1))
    return result


async def _github_text(context: oso.AsyncContext, path: str, ref: str, token: str) -> str:
    url = GITHUB_API + "/repos/" + REPO + "/contents/" + path + "?ref=" + ref
    headers = {"accept": "application/vnd.github.raw", "user-agent": "oso-pgf-monitor", "authorization": "Bearer " + token}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            res = await context.fetch(url, headers=headers, timeout=FETCH_TIMEOUT_S)
            text = res.text()
            if res.status == 200:
                return str(text)
            if res.status < 500 and res.status != 429:
                raise RuntimeError("GitHub " + str(res.status) + " for " + path)
        except RuntimeError:
            raise
        except Exception:
            if attempt == MAX_ATTEMPTS:
                raise
        await asyncio.sleep(2 ** attempt)
    raise RuntimeError("GitHub did not answer for " + path)


async def _registry(context: oso.AsyncContext, token: str) -> tuple[str, dict[str, str]]:
    headers = {"accept": "application/vnd.github+json", "user-agent": "oso-pgf-monitor", "authorization": "Bearer " + token}
    res = await context.fetch(GITHUB_API + "/repos/" + REPO + "/commits/" + REF, headers=headers, timeout=FETCH_TIMEOUT_S)
    text = res.text()
    if res.status != 200:
        raise RuntimeError("cannot resolve " + REPO + "@" + REF + ": HTTP " + str(res.status))
    sha = str(json.loads(str(text))["sha"])
    res = await context.fetch(GITHUB_API + "/repos/" + REPO + "/contents/registry?ref=" + sha, headers=headers, timeout=FETCH_TIMEOUT_S)
    text = res.text()
    if res.status != 200:
        raise RuntimeError("cannot list registry/: HTTP " + str(res.status))
    names = sorted(
        str(e["name"]) for e in json.loads(str(text))
        if e.get("type") == "file" and (str(e["name"]).endswith(".yaml") or str(e["name"]) in ("_allowlist.txt", "_sql_allowlist.txt"))
    )
    keep = [n for n in names if not n.startswith("_") or n in ("_allowlist.txt", "_sql_allowlist.txt")]
    texts = await asyncio.gather(*(_github_text(context, "registry/" + n, sha, token) for n in keep))
    return sha, dict(zip(keep, texts))


def _list_file(text: str) -> list[str]:
    return [line.split("#")[0].strip() for line in text.split("\n") if line.split("#")[0].strip()]


def _unbrace(value: Any) -> Any:
    """dlt formats request strings, so the registry writes a literal brace as {{ or }}."""
    if isinstance(value, str):
        return value.replace("{{", "{").replace("}}", "}")
    if isinstance(value, dict):
        return {k: _unbrace(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unbrace(v) for v in value]
    return value


def _request(source: dict[str, Any], token: Optional[str]) -> dict[str, Any]:
    method = str(source.get("method") or "GET").upper()
    url = str(source.get("base_url") or "").rstrip("/") + "/" + str(source.get("query") or "").lstrip("/")
    params = _unbrace(source.get("params"))
    body: Optional[str] = None
    headers = {"accept": "application/json", "user-agent": "oso-pgf-monitor"}
    if params:
        if method == "POST":
            body = json.dumps(params)
            headers["content-type"] = "application/json"
        else:
            url += ("&" if "?" in url else "?") + urlencode(params)
    if token:
        headers["authorization"] = "Bearer " + token
    return {"method": method, "url": url, "body": body, "headers": headers}


def _derive(source: dict[str, Any]) -> Optional[str]:
    """The extract's derive op; the daily view applies the age guard to `age_*` only, as fpm does."""
    extract = source.get("extract")
    if isinstance(extract, dict) and extract.get("derive"):
        return str(extract["derive"])
    return None


def _threshold(sla: dict[str, Any]) -> tuple[Optional[str], Optional[float], Optional[str]]:
    th = sla.get("threshold")
    if not isinstance(th, dict) or th.get("value") is None:
        return None, None, None
    return str(th.get("op")), float(th["value"]), str(th.get("source") or "provisional")


async def _cell(context: oso.AsyncContext, sql: str) -> float:
    result = await context.query(sql)
    frame = await result.as_pd()
    if len(frame.index) != 1 or len(frame.columns) != 1:
        raise ValueError("SQL returned " + str(len(frame.index)) + " rows x " + str(len(frame.columns)) + " columns, expected one cell")
    cell = frame.iat[0, 0]
    if cell is None or (isinstance(cell, float) and math.isnan(cell)):
        raise ValueError("SQL result is not a single non-null cell")
    return float(cell)


@oso.model(
    depends_on=[
        "filecoin.probelab.miner_power_by_agent",
    ],
    external_origins=[
        "https://api.llama.fi",
        "https://api.drand.sh",
        "https://filfox.info",
        "https://api.github.com",
        "https://calibration.filfox.info",
        "https://cid.contact",
        "https://rpc.ankr.com",
        "https://filecoin.blockscout.com",
        "https://filecoin-testnet.blockscout.com",
        "https://filecoin.chain.love",
        "https://calibration.filecoin.chain.love",
        "https://uptimerobot.filecoin.chain.love",
        "https://status.filecoin.io",
        "https://api.goldsky.com",
        "https://api.calibration.node.glif.io",
        "https://hermes.pyth.network",
        "https://drand.cloudflare.com",
        "https://api3.drand.sh",
        "https://stablecoins.llama.fi",
        "https://api.zondax.ch",
        "https://forest-archive.chainsafe.dev",
        "https://dns.google",
        "https://drand.statuspage.io",
        "https://api.geckoterminal.com",
        "https://probelab.io",
    ],
    secrets=["GH_API_TOKEN", "BERYX_API_TOKEN"],
    environment_name="Default",
    capabilities=oso.Capabilities(fetch=True),
    columns=[
        oso.Column(name="poll_slot", type="timestamp"),
        oso.Column(name="observed_at", type="date"),
        oso.Column(name="team", type="varchar"),
        oso.Column(name="function_id", type="varchar"),
        oso.Column(name="metric", type="varchar"),
        oso.Column(name="kind", type="varchar"),
        oso.Column(name="value", type="double"),
        oso.Column(name="status", type="varchar"),
        oso.Column(name="error", type="varchar"),
        oso.Column(name="threshold_op", type="varchar"),
        oso.Column(name="threshold_value", type="double"),
        oso.Column(name="threshold_source", type="varchar"),
        oso.Column(name="measured_at", type="timestamp"),
        oso.Column(name="source_url", type="varchar"),
        oso.Column(name="http_status", type="bigint"),
        oso.Column(name="attempts", type="bigint"),
        oso.Column(name="raw_rows", type="bigint"),
        oso.Column(name="registry_sha", type="varchar"),
        oso.Column(name="run_started_at", type="timestamp"),
        oso.Column(name="derive", type="varchar"),
    ],
)
async def pgf_monitor_readings(context: oso.AsyncContext) -> oso.DataFrame:
    started = datetime.now(timezone.utc).replace(microsecond=0)
    poll_slot = started.replace(minute=0, second=0)
    token = str(await context.secret(REGISTRY_SECRET))
    sha, files = await _registry(context, token)
    hosts = set(_list_file(files.get("_allowlist.txt", "")))
    tables = _list_file(files.get("_sql_allowlist.txt", ""))
    secrets: dict[str, str] = {REGISTRY_SECRET: token}

    jobs: list[dict[str, Any]] = []
    rows_out: list[dict[str, Any]] = []
    for name in sorted(files):
        if not name.endswith(".yaml"):
            continue
        try:
            doc = parse_yaml(files[name])
            team = str(doc["team"])
            functions = list(doc.get("functions") or [])
        except Exception as exc:
            rows_out.append({"team": name[:-5], "function_id": "(registry file)", "metric": None, "kind": None,
                             "value": None, "error": ("cannot read registry/" + name + ": " + str(exc))[:500]})
            continue
        for fn in functions:
            jobs.append({"team": team, "fn": fn})

    gate = asyncio.Semaphore(MAX_PARALLEL)
    requests: dict[str, dict[str, Any]] = {}
    pending: dict[str, Any] = {}
    for job in jobs:
        source = job["fn"].get("source") or {}
        job["error"] = None
        if source.get("kind", "http-json") != "http-json":
            continue
        host = urlparse(str(source.get("base_url") or "")).hostname or ""
        if host not in hosts:
            job["error"] = "egress not allowed: host " + repr(host) + " is not on registry/_allowlist.txt"
            continue
        ref = (source.get("auth") or {}).get("secret_ref")
        token_value: Optional[str] = None
        if ref:
            if ref not in ("GH_API_TOKEN", "BERYX_API_TOKEN"):
                job["error"] = "secret_ref " + str(ref) + " is not declared by this model"
                continue
            if ref not in secrets:
                secrets[ref] = str(await context.secret(ref))
            token_value = secrets[ref]
        req = _request(source, token_value)
        key = json.dumps([req["method"], req["url"], req["body"], ref], sort_keys=True)
        job["request_key"] = key
        job["source_url"] = req["url"]
        if key not in requests:
            requests[key] = req
            pending[key] = asyncio.ensure_future(_fetch(context, gate, req))
    keys = list(pending)
    fetched = dict(zip(keys, await asyncio.gather(*(pending[k] for k in keys))))

    async def evaluate(job: dict[str, Any]) -> dict[str, Any]:
        fn = job["fn"]
        source = fn.get("source") or {}
        sla = fn.get("sla") or {}
        kind = str(source.get("kind", "http-json"))
        op, tv, tsrc = _threshold(sla)
        out: dict[str, Any] = {
            "team": job["team"], "function_id": str(fn.get("function_id")), "metric": sla.get("metric"),
            "kind": kind, "value": None, "error": job.get("error"), "threshold_op": op, "threshold_value": tv,
            "threshold_source": tsrc, "source_url": job.get("source_url"),
            "derive": _derive(source),
        }
        if out["error"]:
            return out
        try:
            if kind == "oso-sql":
                now = datetime.now(timezone.utc)
                window_start = now - timedelta(days=CADENCE_DAYS.get(str(sla.get("cadence", "daily")), 1))
                check_warehouse(str(source.get("sql")), tables)
                out["measured_at"] = now
                out["source_url"] = "oso-warehouse"
                out["value"] = await _cell(context, bind(str(source.get("sql")), window_start, now, now))
                return out
            res = fetched[job["request_key"]]
            out["http_status"] = res["status"]
            out["attempts"] = res["attempts"]
            if res["error"]:
                out["error"] = "fetch failed: " + str(res["error"])
                return out
            now = res["at"] or datetime.now(timezone.utc)
            out["measured_at"] = now
            window_start = now - timedelta(days=CADENCE_DAYS.get(str(sla.get("cadence", "daily")), 1))
            extract = source.get("extract")
            selector = source.get("data_selector")
            if selector is None and isinstance(extract, dict) and extract.get("path") not in (None, "", "$"):
                selector = str(extract.get("path"))
            rows, types = to_rows(res["body"], None if selector is None else str(selector))
            out["raw_rows"] = len(rows)
            transform = fn.get("transform")
            if isinstance(transform, dict) and transform.get("sql"):
                sql = str(transform["sql"])
                check_transform(sql)
                if len(rows) > MAX_VALUES_ROWS:
                    raise ValueError("response has " + str(len(rows)) + " rows, above " + str(MAX_VALUES_ROWS))
                out["value"] = await _cell(context, raw_cte(bind(sql, window_start, now, now), rows, types))
            elif isinstance(extract, dict):
                value = derive_observed(rows, extract, now)
                if value is None:
                    out["error"] = "no value in source response for the measurement window"
                out["value"] = value
            else:
                out["error"] = "function declares neither transform nor extract"
        except Exception as exc:  # one bad function never fails the run
            out["value"] = None
            out["error"] = (type(exc).__name__ + ": " + str(exc))[:500]
        if out["value"] is not None and (math.isnan(out["value"]) or math.isinf(out["value"])):
            out["value"], out["error"] = None, "computed a non-finite value"
        return out

    rows_out.extend(await asyncio.gather(*(evaluate(job) for job in jobs)))

    def ts(value: Any) -> Optional[datetime]:
        return value.astimezone(timezone.utc).replace(tzinfo=None) if isinstance(value, datetime) else None

    observed: date = poll_slot.date()
    records: list[dict[str, Any]] = []
    for row in rows_out:
        record = {name: row.get(name) for name in (
            "team", "function_id", "metric", "kind", "derive", "value", "error", "threshold_op", "threshold_value",
            "threshold_source", "source_url", "http_status", "attempts", "raw_rows")}
        record["poll_slot"] = ts(poll_slot)
        record["observed_at"] = observed
        record["registry_sha"] = sha
        record["run_started_at"] = ts(started)
        record["measured_at"] = ts(row.get("measured_at"))
        record["status"] = "ok" if row.get("value") is not None and not row.get("error") else "error"
        records.append(record)
    schema = pa.schema([
        ("poll_slot", pa.timestamp("us")), ("observed_at", pa.date32()), ("team", pa.string()),
        ("function_id", pa.string()), ("metric", pa.string()), ("kind", pa.string()), ("value", pa.float64()),
        ("status", pa.string()), ("error", pa.string()), ("threshold_op", pa.string()), ("threshold_value", pa.float64()),
        ("threshold_source", pa.string()), ("measured_at", pa.timestamp("us")), ("source_url", pa.string()),
        ("http_status", pa.int64()), ("attempts", pa.int64()), ("raw_rows", pa.int64()),
        ("registry_sha", pa.string()), ("run_started_at", pa.timestamp("us")),
        ("derive", pa.string()),
    ])
    return pa.Table.from_pylist(records, schema=schema)
