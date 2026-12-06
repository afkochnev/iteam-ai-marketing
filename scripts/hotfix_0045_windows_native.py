"""Exact b17 -> 0515 native Windows execution. Import has no side effects.

All normal mutation phases revalidate both owner and official release evidence.
No migration, downgrade, purge, broker replay or automatic recovery is implemented.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

import hotfix_0045_windows_admission as admission
from hotfix_0045_windows_reader import WindowsReader, parse
from hotfix_0045_windows_execution_contract import (
    SOURCE_SHA, TARGET_SHA, SCHEMA, PROFILE, canonical, digest, validate_plan, validate_owner, ALLOWED_PACKAGE_FILES,
)
from hotfix_0045_windows_start import clone_document, environment, semantic_config, start_exact, process_identity, held_process

DOCKER = r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"
TASK = "iTeam AI Marketing - Auto Start"
NETWORK = "iteam_windows_transfer_default"
KERNEL_SHA = "1fc4bed667b26d521356be82227b1e9ccd70643a07c20c519725455030eb69ec"
HEX = re.compile(r"[a-f0-9]{64}\Z")
CID = HEX
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,62}\Z")
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
PERMISSIONS_SQL = "\nSELECT json_build_object(\n 'roles',(SELECT coalesce(json_agg(to_jsonb(r) ORDER BY rolname),'[]') FROM\n   (SELECT rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,\n     rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil::text,rolconfig\n    FROM pg_roles WHERE rolname !~ '^pg_') r),\n 'memberships',(SELECT coalesce(json_agg(to_jsonb(m) ORDER BY role,member),'[]') FROM\n   (SELECT a.rolname role,b.rolname member,x.admin_option,x.inherit_option,x.set_option FROM pg_auth_members x\n    JOIN pg_roles a ON a.oid=x.roleid JOIN pg_roles b ON b.oid=x.member\n    WHERE a.rolname !~ '^pg_' OR b.rolname !~ '^pg_') m),\n 'database',(SELECT json_build_object('name',datname,'owner',pg_get_userbyid(datdba),\n     'acl',datacl::text) FROM pg_database WHERE datname=current_database()),\n 'schemas',(SELECT coalesce(json_agg(to_jsonb(s) ORDER BY name),'[]') FROM\n   (SELECT nspname name,pg_get_userbyid(nspowner) owner,nspacl::text acl\n    FROM pg_namespace WHERE nspname='public') s),\n 'relations',(SELECT coalesce(json_agg(to_jsonb(r) ORDER BY name),'[]') FROM\n   (SELECT c.relname name,c.relkind,pg_get_userbyid(c.relowner) owner,c.relacl::text acl\n    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace\n    WHERE n.nspname='public') r),\n 'functions',(SELECT coalesce(json_agg(to_jsonb(f) ORDER BY identity),'[]') FROM\n   (SELECT n.nspname||'.'||p.proname||'('||pg_get_function_identity_arguments(p.oid)||')' identity,\n      pg_get_userbyid(p.proowner) owner,p.proacl::text acl\n    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public') f),\n 'defaults',(SELECT coalesce(json_agg(to_jsonb(d) ORDER BY owner,schema,kind),'[]') FROM\n   (SELECT pg_get_userbyid(a.defaclrole) owner,coalesce(n.nspname,'') schema,\n      a.defaclobjtype kind,a.defaclacl::text acl FROM pg_default_acl a\n    LEFT JOIN pg_namespace n ON n.oid=a.defaclnamespace) d),\n 'indexes',(SELECT coalesce(json_agg(to_jsonb(i) ORDER BY tablename,indexname),'[]') FROM\n   (SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public') i),\n 'sequences',(SELECT coalesce(json_agg(to_jsonb(s) ORDER BY sequencename),'[]') FROM\n   (SELECT schemaname,sequencename,sequenceowner,data_type::text,start_value,\n      min_value,max_value,increment_by,cycle,cache_size,last_value\n    FROM pg_sequences WHERE schemaname='public') s));\n"


class NativeError(RuntimeError):
    def __init__(self, code):
        self.code = "HOTFIX0045_NATIVE_" + code
        super().__init__(self.code)


def need(value, code):
    if not value:
        raise NativeError(code)


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def utc(value):
    need(type(value) is str, "TIMESTAMP")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        raise NativeError("TIMESTAMP") from None
    need(result.tzinfo is not None and result.utcoffset().total_seconds() == 0, "TIMESTAMP")
    return result


def _result(value, code):
    need(value.returncode == 0, code)
    need(type(value.stdout) is bytes and len(value.stdout) <= 16 * 1024 * 1024, "OUTPUT_BOUND")
    return value.stdout


def _sql(lab, identity, sql, *, readonly=True):
    return lab._sql_to(identity, sql, readonly=readonly)


def _physical_restore_guard(lab, pg_id, source_pg, anchor):
    need(pg_id == lab.restore_b and source_pg == lab.pg_id and anchor == lab.restore_b_anchor,
         "RESTORE_CONTEXT_CHANGED")
    lab._guard_b()


RestoreError = NativeError
_INDEX_NAME = "uq_studio_wp_revision_active"

_INDEX_TABLE = "studio_wordpress_revisions"

_INDEX_DDL = re.compile(
    r'CREATE UNIQUE INDEX (?:"uq_studio_wp_revision_active"|uq_studio_wp_revision_active)'
    r'(?P<body>(?P<fixed> ON (?:"public"|public)\.(?:"studio_wordpress_revisions"|studio_wordpress_revisions)'
    r' USING btree \((?:"delivery_id"|delivery_id)\) WHERE )(?P<predicate>[\x20-\x7e]{1,4096}))\Z')

def _index_ddl_body(value):
    need(type(value) is str and len(value) <= 4608
         and not any(token in value for token in (";", "--", "/*", "*/", "\\")),
         "INDEX_DDL_FORBIDDEN")
    match = _INDEX_DDL.fullmatch(value)
    need(match is not None, "INDEX_DDL_FORBIDDEN")
    # Validate quote/bracket balance without rewriting a single predicate byte.
    predicate = match["predicate"]
    quote_char, stack, words, word, position = None, [], [], "", 0
    while position < len(predicate):
        char = predicate[position]
        if quote_char:
            if char == quote_char:
                if position + 1 < len(predicate) and predicate[position + 1] == quote_char:
                    position += 2
                    continue
                quote_char = None
        elif char in ("'", '"'):
            if word:
                words.append(word.upper()); word = ""
            quote_char = char
        elif char in "([":
            if word:
                words.append(word.upper()); word = ""
            stack.append(char)
        elif char in ")]":
            need(stack and stack.pop() == {")": "(", "]": "["}[char],
                 "INDEX_DDL_FORBIDDEN")
        elif char.isalnum() or char == "_":
            word += char
        elif word:
            words.append(word.upper()); word = ""
        position += 1
    if word:
        words.append(word.upper())
    need(not quote_char and not stack and not set(words) & {
        "SELECT", "INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP", "COPY",
        "DO", "GRANT", "REVOKE", "COMMIT", "ROLLBACK", "SAVEPOINT", "UNION",
        "TABLESPACE", "CONCURRENTLY", "INCLUDE"}, "INDEX_DDL_FORBIDDEN")
    return match["fixed"], match["body"]

def _single_index_difference(before, after):
    if type(before) is not dict or type(after) is not dict:
        return None
    left, right = before.get("indexes"), after.get("indexes")
    if type(left) is not list or type(right) is not list or len(left) != len(right):
        return None
    changed = [position for position in range(len(left)) if left[position] != right[position]]
    if len(changed) != 1:
        return None
    position = changed[0]
    old, new = left[position], right[position]
    if (type(old) is not dict or type(new) is not dict
        or set(old) != {"tablename", "indexname", "indexdef"} or set(new) != set(old)
        or old["tablename"] != _INDEX_TABLE or new["tablename"] != _INDEX_TABLE
        or old["indexname"] != _INDEX_NAME or new["indexname"] != _INDEX_NAME):
        return None
    # Selection only: every other original field remains strictly equal.
    selected = dict(after)
    selected["indexes"] = list(right)
    selected["indexes"][position] = dict(new, indexdef=old["indexdef"])
    if selected != before:
        return None
    try:
        old_fixed, _ = _index_ddl_body(old["indexdef"])
        new_fixed, _ = _index_ddl_body(new["indexdef"])
    except RestoreError:
        return None
    return (old["indexdef"], new["indexdef"]) if old_fixed == new_fixed else None

def _index_metadata_sql(probe):
    return """
WITH selected AS (
SELECT ic.relname AS selected_name,pg_get_indexdef(i.indexrelid) AS definition,jsonb_build_object(
 'table_oid',i.indrelid::bigint,'table_schema',tn.nspname,'table_name',tc.relname,
 'method',am.amname,'relkind',ic.relkind,'persistence',ic.relpersistence,
 'tablespace',ic.reltablespace::bigint,'reloptions',ic.reloptions,
 'indnatts',i.indnatts,'indnkeyatts',i.indnkeyatts,
 'indisunique',i.indisunique,'indnullsnotdistinct',i.indnullsnotdistinct,
 'indisprimary',i.indisprimary,'indisexclusion',i.indisexclusion,
 'indimmediate',i.indimmediate,'indisclustered',i.indisclustered,
 'indisvalid',i.indisvalid,'indcheckxmin',i.indcheckxmin,'indisready',i.indisready,
 'indislive',i.indislive,'indisreplident',i.indisreplident,
 'indkey',i.indkey::text,'indcollation',i.indcollation::text,
 'indclass',i.indclass::text,'indoption',i.indoption::text,
 'indexprs',pg_get_expr(i.indexprs,i.indrelid,true),
 'indpred',pg_get_expr(i.indpred,i.indrelid,true),
 'constraint_dependencies',(SELECT coalesce(jsonb_agg(jsonb_build_object(
    'type',co.contype,'deferrable',co.condeferrable,'deferred',co.condeferred,
    'validated',co.convalidated,'keys',co.conkey::text,'foreign_keys',co.confkey::text,
    'foreign_relation',co.confrelid::bigint)
    ORDER BY co.contype,co.condeferrable,co.condeferred),'[]'::jsonb)
    FROM pg_constraint co WHERE co.conindid=i.indexrelid)
) AS metadata
FROM pg_index i JOIN pg_class ic ON ic.oid=i.indexrelid
JOIN pg_namespace ni ON ni.oid=ic.relnamespace
JOIN pg_class tc ON tc.oid=i.indrelid JOIN pg_namespace tn ON tn.oid=tc.relnamespace
JOIN pg_am am ON am.oid=ic.relam
WHERE ni.nspname='public' AND tn.nspname='public'
AND tc.relname='studio_wordpress_revisions'
AND ic.relname IN ('""" + probe + """','uq_studio_wp_revision_active'))
SELECT json_build_object(
 'probe',(SELECT metadata FROM selected WHERE selected_name='""" + probe + """'),
 'actual',(SELECT metadata FROM selected WHERE selected_name='uq_studio_wp_revision_active'),
 'actual_definition',(SELECT definition FROM selected WHERE selected_name='uq_studio_wp_revision_active'));
"""

def _index_metadata_valid(value):
    integers = {"table_oid", "tablespace", "indnatts", "indnkeyatts"}
    booleans = {"indisunique", "indnullsnotdistinct", "indisprimary", "indisexclusion",
                "indimmediate", "indisclustered", "indisvalid", "indcheckxmin",
                "indisready", "indislive", "indisreplident"}
    strings = {"table_schema", "table_name", "method", "relkind", "persistence",
               "indkey", "indcollation", "indclass", "indoption", "indpred"}
    keys = integers | booleans | strings | {"reloptions", "indexprs", "constraint_dependencies"}
    if (type(value) is not dict or set(value) != keys
        or any(type(value[key]) is not int for key in integers)
        or any(type(value[key]) is not bool for key in booleans)
        or any(type(value[key]) is not str for key in strings)
        or value["table_oid"] <= 0 or value["tablespace"] < 0
        or value["indnatts"] != 1 or value["indnkeyatts"] != 1
        or value["table_schema"] != "public" or value["table_name"] != _INDEX_TABLE
        or value["method"] != "btree" or value["relkind"] != "i" or value["persistence"] != "p"
        or not value["indpred"]
        or any(re.fullmatch(r"[0-9]+", value[key]) is None
               for key in ("indkey", "indcollation", "indclass", "indoption"))
        or int(value["indkey"]) <= 0 or int(value["indclass"]) <= 0
        or (value["indexprs"] is not None and type(value["indexprs"]) is not str)
        or (value["reloptions"] is not None
            and (type(value["reloptions"]) is not list
                 or any(type(item) is not str for item in value["reloptions"])))
        or type(value["constraint_dependencies"]) is not list):
        return False
    for dependency in value["constraint_dependencies"]:
        if (type(dependency) is not dict or set(dependency) != {
                "type", "deferrable", "deferred", "validated", "keys", "foreign_keys", "foreign_relation"}
            or type(dependency["type"]) is not str
            or any(type(dependency[key]) is not bool for key in ("deferrable", "deferred", "validated"))
            or any(dependency[key] is not None and type(dependency[key]) is not str
                   for key in ("keys", "foreign_keys"))
            or type(dependency["foreign_relation"]) is not int or dependency["foreign_relation"] < 0):
            return False
    return True

def _owned_index_witness(lab, original, restored, context):
    need(type(context) is dict and set(context) == {"pg_id", "source_pg", "anchor"},
         "INDEX_CONTEXT_INVALID")
    pg_id, source_pg, anchor = (context[key] for key in ("pg_id", "source_pg", "anchor"))
    _, body = _index_ddl_body(original)
    _index_ddl_body(restored)
    def guard():
        _physical_restore_guard(lab, pg_id, source_pg, anchor)
    def clean():
        guard()
        need(_sql(lab, pg_id, "SELECT count(*) FROM pg_stat_activity WHERE "
                  "datname=current_database() AND backend_type='client backend' "
                  "AND pid<>pg_backend_pid();") == "0", "INDEX_PROBE_SESSION_REMAINS")
        need(_sql(lab, pg_id, "SELECT count(*) FROM pg_class c JOIN pg_namespace n "
                  "ON n.oid=c.relnamespace WHERE n.nspname='public' "
                  "AND c.relname LIKE 'm2_index_probe_%';") == "0", "INDEX_PROBE_REMAINS")
    clean()
    need(_sql(lab, pg_id, "SELECT current_setting('default_transaction_read_only');",
              readonly=False) == "off", "INDEX_PROBE_AFTER_READONLY_FENCE")
    probe = "m2_index_probe_" + secrets.token_hex(8)
    sql = ("BEGIN;\nSET LOCAL statement_timeout='10000ms';\nSET LOCAL lock_timeout='2000ms';\n"
           + 'CREATE UNIQUE INDEX "' + probe + '"' + body + ";\n"
           + _index_metadata_sql(probe) + "\nROLLBACK;\n")
    args = ["exec", "-i", "--env=PGCONNECT_TIMEOUT=5", "--env=PGOPTIONS=-c default_transaction_read_only=off", pg_id,
            "timeout", "-s", "KILL", "45", "psql", "-XqAt", "--no-password",
            "--set=ON_ERROR_STOP=1", "--username=" + OWNER, "--dbname=" + DATABASE]
    try:
        guard()
        raw = _result(lab.docker(args, input=sql.encode(), timeout=50), "INDEX_PROBE_FAILED")
        result = parse(raw)
    finally:
        # psql ON_ERROR_STOP/connection close also rolls back failed transactions.
        # Neither an open session nor a remaining probe may be accepted.
        clean()
    need(type(result) is dict and set(result) == {"probe", "actual", "actual_definition"}
         and _index_metadata_valid(result["probe"]) and _index_metadata_valid(result["actual"])
         and type(result["actual_definition"]) is str and result["actual_definition"] == restored,
         "INDEX_WITNESS_CATALOG_INVALID")
    metadata = result["probe"]
    need(metadata.get("method") == "btree" and metadata.get("indisunique") is True
         and metadata.get("indisvalid") is True and metadata.get("indisready") is True
         and metadata.get("indislive") is True and metadata.get("indnkeyatts") == 1
         and metadata.get("indnatts") == 1 and metadata == result["actual"],
         "INDEX_PARSER_NOT_EQUIVALENT")
    return {"status": "OWNED_INDEX_PARSER_EQUIVALENT",
            "source_definition_sha256": digest(original),
            "restored_definition_sha256": digest(restored),
            "metadata_sha256": digest(metadata), "temporary_database_writes": 1,
            "persistent_database_writes": 0, "rolled_back": True}


class _Reader(WindowsReader):
    def __init__(self, backend):
        super().__init__(backend.root, expected_source_hashes=admission.SOURCE_FILES)
        self.backend = backend

    def _run(self, arguments, *, payload=None, maximum=30):
        return _result(self.backend._run(arguments, input=payload, timeout=maximum), "READ_FAILED")


class NativeBackend:
    def __init__(self, root, package, plan_path, owner_path, owner_sha256,
                 approval_run_id, cosign, *, runner=subprocess.run,
                 process_factory=subprocess.Popen, clock=time.monotonic):
        self.root, self.package = Path(root), Path(package)
        self.plan_path, self.owner_path = Path(plan_path), Path(owner_path)
        self.owner_sha256, self.approval_run_id, self.cosign = owner_sha256, approval_run_id, cosign
        self.runner, self.process_factory, self.clock = runner, process_factory, clock
        self.auth = None
        self.emergency_until = None
        self.runtime = None
        self.known_targets = {}
        self.source_raw = {}
        self.checkpoint = None
        self.restore_b = None
        self.bridge_child = None
        self.reader = _Reader(self)
        self.temporary = {}
        self._kernel_io = False
        self.created_candidates = {}
        self.removed_ids = set()
        self.kernel_temporary = {}
        self.startup_mutation_started = False
        self.effect_started = False
        self._held_source_bridge = False

    def _proof(self, phase, evidence):
        return {"status": "VERIFIED", "phase": phase, "binding_sha256": digest(self.auth),
                "evidence": evidence}

    def _path(self, relative, base=None):
        base = self.root if base is None else Path(base)
        need(type(relative) is str and relative and "\\" not in relative
             and not Path(relative).is_absolute()
             and all(part not in {"", ".", ".."} and ":" not in part for part in relative.split("/")),
             "PATH")
        target = base.joinpath(*relative.split("/"))
        need(target.resolve().is_relative_to(base.resolve()), "PATH")
        for part in [base, target, *target.parents]:
            if part == base.parent:
                break
            need(not part.is_symlink() and not getattr(part, "is_junction", lambda: False)(), "LINK")
        return target

    def _save(self, path, value, *, replace=False):
        raw = canonical(value)
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if replace:
            temporary = path.with_name(path.name + ".new-" + secrets.token_hex(8))
            with temporary.open("xb") as stream:
                stream.write(raw); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, path)
        else:
            with path.open("xb") as stream:
                stream.write(raw); stream.flush(); os.fsync(stream.fileno())

    def _remaining(self, maximum=60):
        deadline = self.emergency_until if self.emergency_until is not None else self.deadline
        left = deadline - self.clock()
        need(left > 0, "EMERGENCY_EXPIRED" if self.emergency_until else "WINDOW_EXPIRED")
        return min(maximum, left)

    def _host_env(self, extra=None):
        names = {"SystemRoot", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
                 "APPDATA", "LOCALAPPDATA", "ProgramFiles", "ProgramData", "COMSPEC"}
        result = {k: v for k, v in os.environ.items() if k in names}
        result.update(extra or {})
        need(not any(k.upper().startswith("DOCKER_") for k in result), "DOCKER_ENV")
        result.update({"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
                       "ALL_PROXY": "http://127.0.0.1:9", "NO_PROXY": "",
                       "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        return result

    def _run(self, args, *, input=None, env=None, timeout=60, check=True):
        args = list(map(str, args))
        need(args and all("\x00" not in a for a in args), "ARGUMENT")
        if Path(args[0]).name.lower() in {"docker", "docker.exe"}:
            need(args[1:3] == ["--context", "desktop-linux"], "DOCKER_CONTEXT")
            args[0] = DOCKER
        if self.emergency_until is not None:
            self._emergency_command(args, input)
        elif args[0] == DOCKER and not self._kernel_io:
            self._docker_guard(args[3:], input)
        limit = self._remaining(timeout) if self.auth else timeout
        try:
            value = self.runner(args, input=input, env=self._host_env(env), capture_output=True,
                                timeout=limit, check=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            raise NativeError("COMMAND_FAILED") from None
        if check:
            need(value.returncode == 0, "COMMAND_FAILED")
        need(type(value.stdout) is bytes and len(value.stdout) <= 16 * 1024 * 1024,
             "OUTPUT_BOUND")
        return value

    def docker(self, args, *, input=None, env=None, timeout=60, check=True):
        result = self._run([DOCKER, "--context", "desktop-linux", *args],
                           input=input, env=env, timeout=timeout, check=check)
        if args and args[0] == "create" and result.returncode == 0:
            cid = result.stdout.decode().strip()
            need(CID.fullmatch(cid), "CREATED_ID")
            self.temporary[cid] = {"name": args[args.index("--name") + 1]}
        if args and args[0] == "rm" and result.returncode == 0:
            removed = {v for v in args[1:] if CID.fullmatch(v)}
            self.removed_ids.update(removed)
            for cid in removed:self.temporary.pop(cid,None)
        return result

    def _known_ids(self):
        if not hasattr(self, "plan"):
            return set()
        return ({r["id"] for r in self.plan["source_anchors"]["applications"].values()}
                | {r["id"] for r in self.plan["source_anchors"]["datastores"].values()}
                | {r["id"] for r in self.known_targets.values()} | set(self.temporary) | set(self.created_candidates) | self.removed_ids)

    def _docker_guard(self, args, payload):
        need(type(args) is list and args and all(type(v) is str for v in args), "DOCKER_ARGUMENTS")
        action = args[0]
        if action == "context":
            need(args == ["context", "inspect", "desktop-linux"], "DOCKER_ACTION"); return
        if action == "image":
            allowed = set(admission.TARGET_REFS.values()) | set(admission.SOURCE_IMAGES.values())
            allowed |= {r["id"] for r in self.plan["target_local_images"].values()}
            allowed |= {r["image"] for r in self.plan["source_anchors"]["datastores"].values()}
            need(len(args) >= 3 and args[1] == "inspect" and all(v in allowed for v in args[2:]), "IMAGE_SCOPE"); return
        if action == "network":
            need(args == ["network", "inspect", NETWORK], "NETWORK_SCOPE"); return
        if action == "ps":
            need(args[1:3] == ["-aq", "--no-trunc"] and len(args) in {5,7}, "PS_SCOPE")
            filters = args[3:]
            need(all(filters[i] == "--filter" for i in range(0,len(filters),2)), "PS_SCOPE")
            first = filters[1]
            need(first.startswith("label=com.docker.compose.project=")
                 and first.split("=",2)[2] in admission.PROJECTS, "PS_SCOPE")
            if len(filters) == 4:
                need(filters[3].startswith("label=com.docker.compose.service=")
                     and filters[3].split("=",2)[2] in {v.split("/")[1] for v in admission.APPLICATIONS}, "PS_SCOPE")
            return
        if action == "inspect":
            need(len(args) >= 2 and all(v in self._known_ids() for v in args[1:]), "UNOWNED_TARGET"); return
        apps = {r["id"] for r in self.plan["source_anchors"]["applications"].values()}
        apps |= {r["id"] for r in self.known_targets.values()}
        temporary = set(self.temporary)
        if action in {"start", "stop", "rm"}:
            ids = args[1:]
            if action == "stop":
                need(args[1:3] == ["--time", "210"], "STOP_SCOPE"); ids = args[3:]
            if action == "start" and args[1:3] == ["-a", "-i"]:
                ids = args[3:]
            if action == "rm" and args[1:2] == ["-f"]:
                ids = args[2:]; need(all(v in temporary for v in ids), "FORCE_REMOVE_SCOPE")
            need(ids and all(v in apps | temporary for v in ids), "UNOWNED_MUTATION"); return
        if action == "compose":
            need(len(args) == 15 and args[1] == "--project-name" and args[2] in admission.PROJECTS
                 and args[3] == "--project-directory" and args[4] == str(self.root / "windows")
                 and args[5] == "-f" and Path(args[6]).resolve().is_relative_to((self.sidecar/"recipes").resolve())
                 and args[7:14] == ["up","--no-start","--no-deps","--no-build","--pull","never","--no-recreate"]
                 and args[2]+"/"+args[14] in admission.APPLICATIONS, "COMPOSE_SCOPE")
            return
        if action == "create":
            need("--name" in args,"CREATE_SCOPE")
            name=args[args.index("--name")+1]
            if name.startswith("iteam-hotfix-queue-"):
                nonce=name.removeprefix("iteam-hotfix-queue-")
                need(re.fullmatch(r"[a-f0-9]{24}",nonce),"CREATE_SCOPE")
                exact=["create","--pull=never","--name",name,"--label","iteam.hotfix0045.observer="+nonce,
                    "--network",NETWORK,"--restart=no","--read-only","--cap-drop=ALL",
                    "--security-opt=no-new-privileges","-i","--env","REDIS_URL","--entrypoint","python",
                    self.plan["target_local_images"]["backend"]["id"],"-B","-"]
            else:
                need(name==getattr(self,"restore_b_name",None)
                     and re.fullmatch(r"[a-f0-9]{24}",getattr(self,"restore_b_nonce","")),"CREATE_SCOPE")
                exact=["create","--pull=never","--name",name,"--label","iteam.hotfix0045.restore="+self.restore_b_nonce,
                    "--network","none","--restart=no","--tmpfs","/var/lib/postgresql/data:rw,size=1073741824",
                    "--env","PGDATA=/var/lib/postgresql/data/pgdata","--env","POSTGRES_USER="+self.source_plan["database_user"],
                    "--env","POSTGRES_DB=postgres","--env","POSTGRES_PASSWORD",
                    self.plan["source_anchors"]["datastores"]["postgres"]["image"]]
            need(args==exact and payload is None,"CREATE_SCOPE");return
        if action == "exec":
            position = 1
            while position < len(args) and args[position].startswith("-"):
                need(args[position] == "-i" or args[position] in {
                    "--env=PGCONNECT_TIMEOUT=5", "--env=PGOPTIONS=-c default_transaction_read_only=off"}, "EXEC_OPTION")
                position += 1
            need(position < len(args) and args[position] in self._known_ids(), "UNOWNED_EXEC")
            cid, command = args[position], args[position+1:]
            need(command, "EXEC_COMMAND")
            if cid in {getattr(self,"pg_id",None), self.restore_b}:
                if command[0] == "pg_isready":
                    need(cid == self.restore_b and command == ["pg_isready","--username="+self.source_plan["database_user"],"--dbname=postgres"], "RESTORE_READY_SCOPE");return
                need("psql" in command and type(payload) is bytes and len(payload) <= 16*1024*1024, "SQL_SCOPE")
                if cid == self.pg_id:
                    readonly = payload.startswith(b"BEGIN READ ONLY;") and payload.rstrip().endswith(b"ROLLBACK;")
                    database = self.source_plan["database"]
                    on = ('SET default_transaction_read_only=off;ALTER DATABASE "'+database+'" SET default_transaction_read_only=on;').encode()
                    off = ('SET default_transaction_read_only=off;ALTER DATABASE "'+database+'" SET default_transaction_read_only=off;').encode()
                    need(readonly or payload == on or payload == off and getattr(self,"activation_prepared",False), "WORKING_SQL_WRITE_FORBIDDEN")
                return
            need(cid in apps and command[:2] == ["python","-B"] and
                 (command[2:] == ["-"] and type(payload) is bytes or command[2:3] == ["-c"] and len(command)==4), "APPLICATION_EXEC_SCOPE")
            return
        need(False, "DOCKER_ACTION_FORBIDDEN")

    def _private_bindings(self):
        path = self.root / "windows/existing-private-bindings.json"
        need(file_hash(path) == self.plan["private_bindings_sha256"], "PRIVATE_MANIFEST_CHANGED")
        manifest = parse(path.read_bytes())
        need(type(manifest) is dict and manifest.get("version") == 1
             and set(manifest.get("files", {})) == {
                 "private/user-post-runtime.env", "private/studio-wordpress-production.json",
                 "private/source.env"}, "PRIVATE_MANIFEST")
        files = dict(manifest["files"])
        ai = parse((self.root / "windows/ai-runtime.json").read_bytes())
        fingerprints = ai.get("private_env_sha256")
        need(type(fingerprints) is dict and set(fingerprints) == {
            "ai_worker", "ai_control_worker", "ai_scheduler"}, "AI_PRIVATE_SCOPE")
        files.update({"private/ai-runtime/" + name + ".env": value
                      for name, value in fingerprints.items()})
        for relative, expected in files.items():
            need(type(expected) is str and HEX.fullmatch(expected)
                 and file_hash(self._path(relative)) == expected, "PRIVATE_BINDING_CHANGED")

    def authorize(self):
        need(os.name == "nt" and not os.environ.get("DOCKER_HOST"), "LOCAL_WINDOWS_REQUIRED")
        need(self.root.is_absolute() and self.root.is_dir() and self.root.resolve() == self.root
             and self.package.is_absolute() and self.package.is_dir()
             and self.package.resolve() == self.package and self.root != self.package,
             "EXPLICIT_ROOTS")
        raw = self.plan_path.read_bytes()
        plan = parse(raw)
        need(raw == canonical(plan), "CANONICAL_PLAN_REQUIRED")
        self.plan = validate_plan(plan)
        need(set(plan["package_files"])==ALLOWED_PACKAGE_FILES,"COMPLETE_OPERATIONAL_PACKAGE_REQUIRED")
        need(Path(self.plan["target_root"]) == self.root
             and self.approval_run_id == self.plan["approval_run_id"], "PLAN_TARGET")
        self.plan_sha = digest(plan)
        self.package_sha = digest({"version": 1, "files": plan["package_files"]})
        for relative, expected in plan["package_files"].items():
            need(file_hash(self._path(relative, self.package)) == expected, "PACKAGE_CHANGED")
        import importlib
        modules = ("hotfix_0045_windows_execution", "hotfix_0045_windows_native",
            "hotfix_0045_windows_start", "hotfix_0045_windows_execution_contract",
            "hotfix_0045_windows_admission", "hotfix_0045_windows_reader",
            "hotfix_0045_windows_queue_observer", "hotfix_0045_binding", "hotfix_0045_profiles",
            "hotfix_0045_release", "release_ops")
        loaded_roots=set()
        for name in modules:
            loaded = importlib.import_module(name)
            relative = "scripts/"+name+".py"
            need(relative in plan["package_files"] and type(getattr(loaded,"__file__",None)) is str,
                 "LOADED_MECHANISM_REQUIRED")
            loaded_path = Path(loaded.__file__).resolve()
            loaded_roots.add(loaded_path.parent.parent)
            roots = {self.package.resolve()/"scripts", Path(__file__).resolve().parent}
            need(loaded_path.name == name+".py" and loaded_path.parent in roots
                 and file_hash(loaded_path) == plan["package_files"][relative], "RUNNING_MECHANISM_CHANGED")
        for loaded_root in loaded_roots:
            for relative in ALLOWED_PACKAGE_FILES:
                if relative.startswith("infra/"):
                    need(file_hash(self._path(relative,loaded_root))==plan["package_files"][relative],
                         "LOADED_POLICY_OR_BASELINE_CHANGED")
        main = sys.modules.get("__main__")
        if Path(str(getattr(main,"__file__",""))).name == "hotfix_0045_windows_execution.py":
            need(file_hash(main.__file__) == plan["controller_sha256"], "RUNNING_CONTROLLER_CHANGED")
        owner = validate_owner(self.owner_path.read_bytes(), self.owner_sha256, plan,
                               self.plan_sha, self.package_sha, datetime.now(timezone.utc))
        admission.validate_verifier_files()
        from hotfix_0045_release import verify_approved, trusted_run
        from hotfix_0045_binding import _validated_images
        with tempfile.TemporaryDirectory(prefix="iteam-0515-fresh-") as directory:
            verified = verify_approved(self.approval_run_id, Path(directory) / "verified",
                                       self.cosign, profile=PROFILE)
            need(_validated_images(verified, self.approval_run_id, profile=PROFILE)
                 == admission.TARGET_REFS
                 and verified["approval_receipt_sha256"] == plan["approval_receipt_sha256"]
                 and verified["release"]["build_run_id"] == plan["build_run_id"],
                 "OFFICIAL_RELEASE_CHANGED")
            run = trusted_run(self.approval_run_id, "approve-release.yml")
        expiry = utc(run["updated_at"]).timestamp() + 3600
        need(utc(plan["approval_valid_until_utc"]).timestamp() == expiry,
             "OFFICIAL_EXPIRY_CHANGED")
        until = min(expiry, utc(owner["expires_at_utc"]).timestamp())
        now = datetime.now(timezone.utc).timestamp()
        need(0 < until - now <= 3600, "APPROVAL_EXPIRED")
        auth = {"status": "AUTHORIZED", "operation_id": owner["operation_id"],
                "source_release_sha": SOURCE_SHA, "release_sha": TARGET_SHA, "schema": SCHEMA,
                "package_sha256": self.package_sha, "plan_sha256": self.plan_sha,
                "owner_sha256": self.owner_sha256, "approval_receipt_sha256": plan["approval_receipt_sha256"],
                "approval_run_id": self.approval_run_id,
                "valid_until_utc": datetime.fromtimestamp(until, timezone.utc).isoformat(),
                "emergency_containment_seconds": 600}
        if self.auth is not None:
            need(auth == self.auth and self.emergency_until is None, "AUTHORIZATION_CHANGED")
            self._remaining()
        else:
            self.deadline = self.clock() + min(until - now, 60 * plan["maintenance_window_minutes"])
            self.auth = auth
        self.owner = owner
        self.sidecar = self._path("windows/hotfix-0045/" + owner["operation_id"])
        self._private_bindings()
        context = parse(self.docker(["context", "inspect", "desktop-linux"]).stdout)
        need(type(context) is list and len(context) == 1
             and context[0]["Endpoints"]["docker"]["Host"].startswith("npipe://"), "NPIPE_REQUIRED")
        return deepcopy(auth)

    def _inspect(self, cid):
        need(type(cid) is str and CID.fullmatch(cid), "CONTAINER_ID")
        rows = parse(self.docker(["inspect", cid]).stdout)
        need(type(rows) is list and len(rows) == 1 and rows[0].get("Id") == cid, "EXACT_CONTAINER")
        return rows[0]

    def _inventory(self):
        apps, stores, raw = {}, {}, {}
        for project, expected in admission.PROJECTS.items():
            services = set(expected) | ({"postgres", "redis"} if project == "iteam_windows_transfer" else set())
            identifiers = self.docker(["ps", "-aq", "--no-trunc", "--filter",
                                      "label=com.docker.compose.project=" + project]).stdout.decode().split()
            need(len(set(identifiers)) == len(identifiers) and len(identifiers) <= len(services),
                 "OWNED_SERVICE_SET")
            for cid in identifiers:
                row = self._inspect(cid)
                safe = WindowsReader._safe_row(row)
                need(safe["project"] == project and safe["service"] in services, "OWNED_SERVICE_SET")
                key = project + "/" + safe["service"]
                need(key not in raw, "DUPLICATE_SERVICE")
                raw[key] = row
                if safe["service"] in {"postgres", "redis"}:
                    stores[safe["service"]] = safe
                else:
                    apps[key] = safe
        need(set(stores) == {"postgres", "redis"}, "DATASTORES_MISSING")
        for key, row in stores.items():
            need(row == self.plan["source_anchors"]["datastores"][key], "DATASTORE_CHANGED")
        network = parse(self.docker(["network", "inspect", NETWORK]).stdout)[0]
        safe_network = {k: network[k] for k in ("Id", "Name", "Internal", "Driver", "Options", "Labels")}
        need(safe_network == self.plan["source_anchors"]["core_network"]
             and set(network["Containers"]) <= {r["id"] for r in [*apps.values(), *stores.values()]},
             "NETWORK_CHANGED")
        for key, row in apps.items():
            source = self.plan["source_anchors"]["applications"][key]
            target = self.known_targets.get(key)
            need(row["id"] == source["id"] and row["image"] == source["image"]
                 or target is not None and row["id"] == target["id"] and row["image"] == target["image"],
                 "UNKNOWN_APPLICATION")
        self.pg_id = stores["postgres"]["id"]
        return {"applications": apps, "datastores": stores, "core_network": safe_network}, raw

    def preflight(self):
        self.authorize()
        self.reader.deadline = time.monotonic() + 300
        before = self.reader.observe(admission.TARGET_REFS)
        after = self.reader.observe(admission.TARGET_REFS)
        admission.validate_pair(before, after)
        need(after["target_images"]==self.plan["target_local_images"]
             and after["recovery_images"]==self.plan["source_recovery_images"],"ACTUAL_SIGNED_LOCAL_MAPPING_CHANGED")
        need(digest(admission.stable_snapshot(after)) == self.plan["source_observation_sha256"],
             "SOURCE_OBSERVATION_CHANGED")
        self.source_plan = parse((self.root / "windows/0045-plan.json").read_bytes())
        self.pg_id = after["datastores"]["postgres"]["id"]
        _, self.source_raw = self._inventory()
        self.source_raw = {key: value for key, value in self.source_raw.items()
                           if key in admission.APPLICATIONS}
        for key, row in self.source_raw.items():
            component = "frontend" if row["Config"]["Labels"]["com.docker.compose.service"] == "frontend" else "backend"
            clone_document(row, self.plan["target_local_images"][component]["id"],
                            self.auth["operation_id"], profile=self._user_profile(dry=True)
                            if key.endswith("/user_post_worker") else None)
        self.old_xml = self._task("export")
        need(hashlib.sha256(self.old_xml).hexdigest() == self.plan["source_task_sha256"],
             "SOURCE_TASK_CHANGED")
        # A local-access bridge is an owned process, never an arbitrary PID.
        self._source_bridge()
        security=self._security(self.pg_id)
        need(all(row.get("inherit_option")is True and row.get("set_option")is True
                 for row in security["memberships"]),"SOURCE_MEMBERSHIP_OPTIONS_UNSUPPORTED")
        return self._proof("preflight", {"applications": 12,
            "source_observation_sha256": self.plan["source_observation_sha256"], "task_state": "Ready",
            "local_images_verified": True, "datastores_unchanged": True, "network_unchanged": True})

    def _task(self, action, xml=None):
        scripts = {
            "state": "$t=Get-ScheduledTask -TaskName $env:ITEAM_TASK;[Console]::Write([string]$t.State)",
            "export_live": "$t=Get-ScheduledTask -TaskName $env:ITEAM_TASK;[Console]::Write((Export-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath))",
            "export": "$t=Get-ScheduledTask -TaskName $env:ITEAM_TASK;if($t.State -eq 'Running'){throw 'RUNNING'};[Console]::Write((Export-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath))",
            "disable": "Disable-ScheduledTask -TaskName $env:ITEAM_TASK|Out-Null",
            "enable": "Enable-ScheduledTask -TaskName $env:ITEAM_TASK|Out-Null",
            "register": "$x=[IO.File]::ReadAllText($env:ITEAM_XML);Register-ScheduledTask -TaskName $env:ITEAM_TASK -Xml $x -Force|Out-Null",
        }
        need(action in scripts, "TASK_ACTION")
        env = {"ITEAM_TASK": TASK}
        if xml is not None:
            need(Path(xml).resolve().is_relative_to(self.sidecar.resolve()), "TASK_XML_PATH")
            env["ITEAM_XML"] = str(xml)
        prefix = "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
        return self._run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                          prefix + scripts[action]], env=env, timeout=35).stdout

    def close_barrier(self):
        # Controller has just performed the authoritative fresh check. Do not
        # introduce a second network failure before the first proven effect.
        need(self.auth is not None,"AUTHORIZATION_REQUIRED")
        self._remaining()
        need(not self.sidecar.exists(), "NEW_OPERATION_REQUIRED")
        self.effect_started = True
        self.sidecar.mkdir(parents=True, exist_ok=False)
        need(hashlib.sha256(self.old_xml).hexdigest()==self.plan["source_task_sha256"],"SOURCE_TASK_CHANGED")
        (self.sidecar/"source-task.xml").write_bytes(self.old_xml)
        self._save(self.sidecar / "barrier.json", {"phase": "BLOCKED", "binding_sha256": digest(self.auth)})
        original = self.root / "windows/0045-admission.json"
        (self.sidecar / "source-admission.json").write_bytes(original.read_bytes())
        self._save(original, {"phase": "BLOCKED", "release_sha": SOURCE_SHA}, replace=True)
        return self._proof("close_barrier", {"barrier": "BLOCKED"})

    def disable_task(self):
        self.authorize()
        need(self._task("state").decode().strip() in {"Ready", "Disabled"}, "TASK_RACE")
        self._task("disable")
        need(self._task("state").decode().strip() == "Disabled", "TASK_DISABLE_FAILED")
        return self._proof("disable_task", {"task_state": "Disabled"})

    def stop_all(self):
        self.authorize()
        self._stop_source_bridge()
        inventory, _ = self._inventory()
        need(inventory["applications"] == self.plan["source_anchors"]["applications"], "SOURCE_CHANGED")
        for services in ({"backend", "frontend", "ai_scheduler", "publication_scheduler"},
                         {"ai_control_worker", "publication_control_worker"},
                         {"ai_worker", "publication_worker", "metrics_worker",
                          "marketing_experiments_worker", "user_post_worker", "studio_wordpress_worker"}):
            ids = [r["id"] for r in inventory["applications"].values() if r["service"] in services]
            if ids:
                self.docker(["stop", "--time", "210", *ids], timeout=240)
        current, rows = self._inventory()
        need(len(current["applications"]) == 12 and not any(r["running"] for r in current["applications"].values()),
             "WRITERS_NOT_STOPPED")
        need(all(rows[k]["State"].get("OOMKilled") is False
                 and rows[k]["State"].get("ExitCode") != 137 for k in current["applications"]),
             "NON_GRACEFUL_SHUTDOWN")
        return self._proof("stop_all", {"applications_stopped": 12, "graceful_shutdown": True})

    def _sql_to(self, cid, sql, *, readonly=True, database=None):
        need(cid == self.pg_id or cid == self.restore_b, "SQL_TARGET")
        if cid == self.restore_b:
            self._guard_b()
        database = database or self.source_plan["database"]
        user = self.source_plan["database_user"]
        need(IDENT.fullmatch(database) and IDENT.fullmatch(user), "DATABASE_IDENTITY")
        payload = ("BEGIN READ ONLY;\n" if readonly else "BEGIN;\n") + (
            "SET LOCAL statement_timeout='10000ms';SET LOCAL lock_timeout='2000ms';\n") + sql + (
            "\nROLLBACK;\n" if readonly else "\nCOMMIT;\n")
        args = ["exec", "-i"]
        if cid == self.restore_b:
            args += ["--env=PGOPTIONS=-c default_transaction_read_only=off"]
        args += [cid, "psql", "-XqAt", "--no-password", "--set=ON_ERROR_STOP=1",
                 "--username=" + user, "--dbname=" + database]
        return self.docker(args, input=payload.encode(), timeout=30).stdout.decode().strip()

    def _queues(self):
        self.reader.deadline = time.monotonic() + 120
        # The source snapshot's readonly observer is exec'd in an owned stopped-state
        # temporary container by the kernel-free literal observer, never a business worker.
        image = self.plan["target_local_images"]["backend"]["id"]
        key = "iteam_windows_transfer/backend"
        env = environment(self.source_raw[key])
        self.reader._validate_connections(env, self.source_plan)
        nonce = secrets.token_hex(12)
        name = "iteam-hotfix-queue-" + nonce
        cid = None
        try:
            p = self.docker(["create", "--pull=never", "--name", name, "--label",
                "iteam.hotfix0045.observer=" + nonce, "--network", NETWORK, "--restart=no",
                "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "-i",
                "--env", "REDIS_URL", "--entrypoint", "python", image, "-B", "-"],
                env={"REDIS_URL": env["REDIS_URL"]})
            cid = p.stdout.decode().strip()
            row = self._inspect(cid)
            need(row["Name"] == "/" + name and row["Image"] == image
                 and row["Config"]["Labels"].get("iteam.hotfix0045.observer") == nonce,
                 "OBSERVER_OWNERSHIP")
            from hotfix_0045_windows_queue_observer import QUEUE_OBSERVER
            value = parse(self.docker(["start", "-a", "-i", cid],
                                     input=QUEUE_OBSERVER.encode(), timeout=90).stdout)
        finally:
            if cid:
                row = self._inspect(cid)
                need(row["Name"] == "/" + name and row["Image"] == image
                     and row["Config"]["Labels"].get("iteam.hotfix0045.observer") == nonce,
                     "OBSERVER_OWNERSHIP")
                self.docker(["rm", "-f", cid])
        need(value.get("status") == "PASS" and value["discovery"]["cursor_complete"] is True
             and value["historical_consumer"] is False and value["unknown_nonempty_lists"] == []
             and value["unacked"] == [], "QUEUES")
        for name, expected in admission.HISTORICAL_QUEUES.items():
            need(value["queues"][name] == expected, "HISTORICAL_QUEUE_CHANGED")
        need(all(value["queues"][q]["count"] == 0 for q in admission.ACTIVE_QUEUES), "ACTIVE_QUEUE")
        return value

    def _quiescence(self, *, passive=False):
        inventory, raw = self._inventory()
        running = [r for r in inventory["applications"].values() if r["running"]]
        need(not running or passive and len(running) == 2
             and {r["service"] for r in running} == {"backend", "frontend"}
             and {r["id"] for r in running} == self.passive_ids, "WRITER_APPEARED")
        sessions = int(self._sql_to(self.pg_id, "SELECT count(*) FROM pg_stat_activity WHERE "
                       "datname=current_database() AND pid<>pg_backend_pid();"))
        need(sessions == 0, "DATABASE_SESSION")
        self.reader.deadline = time.monotonic() + 120
        _, _, business = self.reader._database(inventory["datastores"]["postgres"], self.source_plan)
        need(all(v == 0 for v in business["counts"].values())
             and business["publication_exception_hashes"] == admission.EXCEPTIONS
             and business["historical_run_hashes"] == admission.HISTORICAL_RUNS, "BUSINESS_CHANGED")
        self._queues()
        return {"all_applications_stopped": not running, "anchors_unchanged": True,
                "database_sessions_clear": True}

    def quiescent(self):
        self.authorize()
        passive = bool(getattr(self, "passive_id", None))
        self._quiescence(passive=passive)
        return self._proof("quiescent", {"writers_stopped": True, "database_sessions": 0,
            "active_queues_empty": True, "historical_queues_unchanged": True,
            "datastores_unchanged": True, "network_unchanged": True})

    def fence(self, enabled):
        self.authorize()
        need(type(enabled) is bool, "FENCE_ARGUMENT")
        if not enabled:
            need(getattr(self, "activation_prepared", False), "ACTIVATION_NOT_PREPARED")
        # The only working-DB write is this exact reviewed fence, never arbitrary DDL.
        database = self.source_plan["database"]
        need(IDENT.fullmatch(database), "DATABASE_IDENTITY")
        sql = "SET default_transaction_read_only=off;ALTER DATABASE \"" + database + (
            "\" SET default_transaction_read_only=" + ("on" if enabled else "off") + ";")
        args = ["exec", "-i", self.pg_id, "psql", "-XqAt", "--no-password",
                "--set=ON_ERROR_STOP=1", "--username=" + self.source_plan["database_user"],
                "--dbname=" + database]
        self.docker(args, input=sql.encode(), timeout=20)
        need(self._sql_to(self.pg_id, "SHOW default_transaction_read_only;")
             == ("on" if enabled else "off"), "FENCE_FAILED")
        return self._proof("fence_on" if enabled else "fence_off", {"database_read_only": enabled})

    def _restore_budget(self, maximum):
        left=self._remaining(3600)
        need(left>120,"RESTORE_CLEANUP_RESERVE_REQUIRED")
        return min(maximum,left-120)

    def _kernel(self):
        path = self.root / "tools/windows_m2_checkpoint.py"
        need(file_hash(path) == KERNEL_SHA, "KERNEL_CHANGED")
        spec = importlib.util.spec_from_file_location("hotfix0515_frozen_checkpoint", path)
        value = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = value
        spec.loader.exec_module(value)
        return value

    def _kernel_runner(self, args, **kwargs):
        args = list(map(str, args))
        if self.restore_b and self.restore_b in args:
            self._guard_b()
            if "exec" in args:
                at = args.index("exec") + 1
                args[at:at] = ["--env=PGOPTIONS=-c default_transaction_read_only=off"]
        self._kernel_io = True
        try:
            result=self._run(args, input=kwargs.get("input"), env=kwargs.get("env"),
                             timeout=kwargs.get("timeout", 60), check=False)
            if len(args)>3 and Path(args[0]).name.lower() in {"docker","docker.exe"}:
                tail=args[3:]
                if tail[:1] in (["run"],["create"]) and result.returncode==0:
                    cid=result.stdout.decode().strip()
                    if CID.fullmatch(cid):self.kernel_temporary[cid]=True
                if tail[:1]==["rm"] and result.returncode==0:
                    for cid in tail[1:]:self.kernel_temporary.pop(cid,None)
            return result
        finally:
            self._kernel_io = False

    def _popen(self, args, **kwargs):
        self._remaining()
        kwargs["env"] = self._host_env(kwargs.get("env"))
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return self.process_factory(list(map(str, args)), **kwargs)

    def _approval_guard(self):
        self.authorize()
        return {"approved": True}

    def _security(self, cid):
        return parse(self._sql_to(cid, PERMISSIONS_SQL).encode())

    def _guard_b(self):
        need(self.restore_b is not None and self.restore_b != self.pg_id, "RESTORE_ID")
        row = self._inspect(self.restore_b)
        host = row["HostConfig"]
        need(row["Name"] == "/" + self.restore_b_name
             and row["Image"] == self.plan["source_anchors"]["datastores"]["postgres"]["image"]
             and row["Config"]["Labels"].get("iteam.hotfix0045.restore") == self.restore_b_nonce
             and host["NetworkMode"] == "none" and not host.get("PortBindings")
             and set(row["NetworkSettings"]["Networks"]) == {"none"}
             and not any(m["Type"] in {"bind", "volume"} for m in row["Mounts"])
             and "/var/lib/postgresql/data" in host.get("Tmpfs", {}), "RESTORE_OWNERSHIP")
        need(row["State"]["Running"] is True, "RESTORE_NOT_RUNNING")
        anchor = {k:row[k] for k in ("Id","Image","Mounts","HostConfig")}
        anchor["StartedAt"] = row["State"]["StartedAt"]
        if hasattr(self,"restore_b_physical"):
            need(anchor == self.restore_b_physical, "RESTORE_GENERATION_CHANGED")
        self._quiescence()
        return row

    def _restore_b_acl(self, checkpoint, before):
        # ACL/role proof is separate from the unchanged frozen row/constraint proof.
        image = self.plan["source_anchors"]["datastores"]["postgres"]["image"]
        user, database = self.source_plan["database_user"], self.source_plan["database"]
        self.restore_b_nonce = secrets.token_hex(12)
        self.restore_b_name = "iteam-hotfix-acl-" + self.restore_b_nonce
        password = secrets.token_urlsafe(40)
        cid = None
        try:
            cid = self.docker(["create", "--pull=never", "--name", self.restore_b_name,
                "--label", "iteam.hotfix0045.restore=" + self.restore_b_nonce, "--network", "none",
                "--restart=no", "--tmpfs", "/var/lib/postgresql/data:rw,size=1073741824",
                "--env", "PGDATA=/var/lib/postgresql/data/pgdata", "--env", "POSTGRES_USER=" + user,
                "--env", "POSTGRES_DB=postgres", "--env", "POSTGRES_PASSWORD", image],
                env={"POSTGRES_PASSWORD": password}).stdout.decode().strip()
            need(CID.fullmatch(cid), "RESTORE_CREATE")
            self.restore_b = cid
            self.docker(["start", cid])
            until = self.clock() + min(60, self._remaining())
            while True:
                ready = self.docker(["exec", cid, "pg_isready", "--username=" + user, "--dbname=postgres"],
                                    check=False)
                if ready.returncode == 0:
                    break
                need(self.clock() < until, "RESTORE_START")
                time.sleep(0.25)
            row = self._guard_b()
            self.restore_b_physical = {k:row[k] for k in ("Id","Image","Mounts","HostConfig")}
            self.restore_b_physical["StartedAt"] = row["State"]["StartedAt"]
            self.restore_b_anchor = {"id": cid, "name": self.restore_b_name, "image": image}
            roles = before["roles"]
            statements = []
            for role in roles:
                name = role["rolname"]
                need(type(name) is str and IDENT.fullmatch(name) and not name.startswith("pg_"), "ROLE_NAME")
                attrs = []
                for key, yes, no in (("rolsuper", "SUPERUSER", "NOSUPERUSER"),
                                    ("rolinherit", "INHERIT", "NOINHERIT"),
                                    ("rolcreaterole", "CREATEROLE", "NOCREATEROLE"),
                                    ("rolcreatedb", "CREATEDB", "NOCREATEDB"),
                                    ("rolcanlogin", "LOGIN", "NOLOGIN"),
                                    ("rolreplication", "REPLICATION", "NOREPLICATION"),
                                    ("rolbypassrls", "BYPASSRLS", "NOBYPASSRLS")):
                    need(type(role[key]) is bool, "ROLE_ATTRIBUTE")
                    attrs.append(yes if role[key] else no)
                need(type(role["rolconnlimit"])is int and -1<=role["rolconnlimit"]<=2147483647,"ROLE_CONNECTION_LIMIT")
                attrs += ["CONNECTION LIMIT",str(role["rolconnlimit"])]
                valid=role.get("rolvaliduntil")
                need(valid is None or type(valid)is str and len(valid)<=80 and "\x00" not in valid,"ROLE_VALID_UNTIL")
                suffix="" if valid is None else " VALID UNTIL '"+valid.replace("'","''")+"'"
                statements.append(("ALTER" if name == user else "CREATE") + ' ROLE "' + name
                                  + '" ' + " ".join(attrs) + suffix + ";")
                for setting in role.get("rolconfig") or []:
                    need(type(setting) is str and "=" in setting and "\x00" not in setting, "ROLE_SETTING")
                    key, val = setting.split("=", 1)
                    need(re.fullmatch(r"[a-z][a-z0-9_.]{0,100}", key), "ROLE_SETTING")
                    statements.append('ALTER ROLE "' + name + '" SET "' + key + "\" TO '"
                                      + val.replace("'", "''") + "';")
            for member in before["memberships"]:
                need(IDENT.fullmatch(member["role"]) and IDENT.fullmatch(member["member"])
                     and type(member["admin_option"]) is bool, "MEMBERSHIP")
                need(member.get("inherit_option") is True and member.get("set_option") is True,
                     "MEMBERSHIP_OPTIONS_UNSUPPORTED")
                statements.append('GRANT "' + member["role"] + '" TO "' + member["member"] + '"'
                                  + (" WITH ADMIN OPTION" if member["admin_option"] else "") + ";")
            self._sql_to(cid, "\n".join(statements), readonly=False, database="postgres")
            archive, key = (Path(checkpoint["checkpoint_paths"][k]) for k in ("archive", "key"))
            need(file_hash(archive) == checkpoint["archive_sha256"], "ARCHIVE_CHANGED")
            openssl = shutil.which("openssl")
            need(openssl is not None, "OPENSSL_REQUIRED")
            decrypt = restore = None
            try:
                decrypt = self._popen([openssl, "enc", "-d", "-aes-256-cbc", "-pbkdf2",
                    "-iter", "200000", "-md", "sha256", "-in", str(archive), "-pass", "file:" + str(key)],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                restore = self._popen([DOCKER, "--context", "desktop-linux", "exec", "-i",
                    "--env=PGOPTIONS=-c default_transaction_read_only=off", cid, "pg_restore",
                    "--create", "--exit-on-error", "--no-password", "--username=" + user, "--dbname=postgres"],
                    stdin=decrypt.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                decrypt.stdout.close()
                need(restore.wait(timeout=self._restore_budget(300)) == 0
                     and decrypt.wait(timeout=self._remaining(30)) == 0, "RESTORE_ARCHIVE_FAILED")
            finally:
                for process in (restore, decrypt):
                    if process is not None and process.poll() is None:
                        process.kill(); process.wait(timeout=10)
            library = self._kernel()
            budget = library._Budget(self._restore_budget(300), self.clock)
            def constraints(original, actual):
                return library._restored_check_equivalence(original, actual, owned_guard=self._guard_b,
                    postgres_id=cid,user=user,database=database,budget=budget,runner=self._kernel_runner)
            comparison = library._compare(checkpoint,postgres_id=cid,user=user,database=database,
                expected_revision=SCHEMA,budget=budget,runner=self._kernel_runner,
                process_factory=self._popen,constraint_verifier=constraints)
            need(comparison["status"] == "MATCHED_CHECKPOINT" and comparison["revision"] == SCHEMA,
                 "RESTORED_ROWS_OR_SCHEMA_CHANGED")
            after = self._security(cid)
            witness = None
            if after != before:
                difference = _single_index_difference(before, after)
                need(difference is not None, "RESTORED_ROLE_ACL_OR_CATALOG_CHANGED")
                witness = _owned_index_witness(self, difference[0], difference[1],
                    {"pg_id": cid, "source_pg": self.pg_id, "anchor": self.restore_b_anchor})
            self._guard_b()
            return {"roles_acl_sha256": digest(before), "restored_roles_acl_sha256": digest(after),
                    "index_witness": witness, "comparison_sha256":digest(comparison),
                    "owned_cleanup_verified": True}
        finally:
            if cid:
                self._guard_b()
                self.docker(["rm", "-f", cid])
                check = self.docker(["inspect", cid], check=False)
                need(check.returncode != 0, "RESTORE_NOT_REMOVED")
                self.restore_b = None

    def checkpoint_restore(self):
        self.authorize()
        self._quiescence()
        need(self._sql_to(self.pg_id, "SHOW default_transaction_read_only;") == "on", "FENCE_REQUIRED")
        self.security_before = self._security(self.pg_id)
        library = self._kernel()
        local = Path(os.environ["LOCALAPPDATA"])
        output = self.root / "windows/hotfix-0045-checkpoints" / self.auth["operation_id"]
        need(not output.exists(), "NEW_CHECKPOINT_REQUIRED")
        self.checkpoint = library.create_checkpoint(
            checkout_root=self.root, output_root=output,
            archive_root=local / "iTeamBackups", key_root=local / "iTeamBackupKeys",
            postgres_id=self.pg_id, user=self.source_plan["database_user"],
            database=self.source_plan["database"],
            postgres_image_id=self.plan["source_anchors"]["datastores"]["postgres"]["image"],
            expected_revision=SCHEMA, approval_guard=self._approval_guard,
            quiescence_guard=self._quiescence, timeout_seconds=self._restore_budget(1200),
            runner=self._kernel_runner, process_factory=self._popen, clock=self.clock)
        proof = library.verify_checkpoint_restore(self.checkpoint,
            postgres_image_id=self.plan["source_anchors"]["datastores"]["postgres"]["image"],
            timeout_seconds=self._restore_budget(1200), approval_guard=self._approval_guard,
            quiescence_guard=self._quiescence, runner=self._kernel_runner,
            process_factory=self._popen, clock=self.clock)
        need(proof["status"] == "RESTORE_VERIFIED" and proof["owned_container_removed"] is True,
             "RESTORE_REQUIRED")
        acl = self._restore_b_acl(self.checkpoint, self.security_before)
        need(self._security(self.pg_id) == self.security_before, "SOURCE_SECURITY_DRIFT")
        public = {"restore":{k:proof[k] for k in ("status","archive_sha256","postgres_image_id",
                  "network","host_ports","persistent_volumes","plaintext_dump_written",
                  "production_mutations","owned_container_removed")},"acl":acl}
        self.restore_sha = digest(public)
        self._save(self.sidecar / "restore-proof.json", public)
        return self._proof("checkpoint_restore", {
            "archive_sha256": self.checkpoint["archive_sha256"],
            "baseline_sha256": self.checkpoint["baseline_sha256"],
            "restore_proof_sha256": self.restore_sha, "restored_schema": SCHEMA,
            "owned_restore_removed": True, "plaintext_dump_written": False,
            "persistent_database_writes": 0})

    def _user_profile(self, *, dry=False):
        path = self.root / "windows/user-post-runtime.json"
        value = parse(path.read_bytes())
        need(set(value) == {"enabled", "image", "activated_at", "admitted_task_ids", "operator_user_id",
             "model", "worker_sha256", "scope"} and value["image"] == admission.SOURCE_IMAGES["backend"],
             "USER_POST_PROFILE")
        need(value["worker_sha256"] == "79f73fa75bbdf7eab71b85fa0ef709f306e22aff08cdd2b139db69272c5b93c0",
             "USER_POST_WORKER")
        updated = dict(value, image=self.plan["target_local_images"]["backend"]["id"])
        # Preserve activated_at/admitted IDs/model/operator/scope: do not widen business authorization.
        destination = self.sidecar / "user-post-runtime.json"
        if not dry:
            self._save(destination, updated)
        return {"path": str(destination), "sha256": digest(updated)}

    def _assert_public_recipe(self, document, source):
        from urllib.parse import urlsplit,unquote
        raw = canonical(document).decode("utf-8")
        for key,value in environment(source).items():
            sensitive = key in {"DATABASE_URL","REDIS_URL","APP_SECRET","JWT_SECRET","ADMIN_PASSWORD"} or key.endswith(("API_KEY","BOT_TOKEN","ACCESS_TOKEN","API_HASH","_SESSION"))
            if sensitive and value:
                need(value not in raw and json.dumps(value,ensure_ascii=False)[1:-1] not in raw,
                     "PRIVATE_VALUE_IN_PUBLIC_RECIPE")
                if key in {"DATABASE_URL","REDIS_URL"}:
                    password = unquote(urlsplit(value).password or "")
                    if password:
                        need(password not in raw, "PRIVATE_VALUE_IN_PUBLIC_RECIPE")

    def _source_bridge(self):
        expected = self.plan["source_bridge"]
        state = parse((self.root/"windows/publication-runtime-state.json").read_bytes())
        actual = state.get("bridge")
        need(type(actual) is dict and all(actual.get(k)==v for k,v in expected.items()), "SOURCE_BRIDGE_CHANGED")
        need(file_hash(self.root/"tools/windows_live_access.py") == expected["script_sha256"], "SOURCE_BRIDGE_SCRIPT")
        profile = parse((self.root/"windows/publication-runtime.json").read_bytes())
        need(digest(profile) == expected["profile_sha256"], "SOURCE_BRIDGE_PROFILE")
        identity = process_identity(expected["pid"])
        need(identity == {k:expected[k] for k in ("pid","created_ticks","executable")}, "SOURCE_BRIDGE_IDENTITY")
        return identity

    def _stop_source_bridge(self):
        expected = self._source_bridge()
        with held_process(expected["pid"]) as identity:
            need(identity==expected,"SOURCE_BRIDGE_IDENTITY")
            self._held_source_bridge = True
            try:
                self._run(["taskkill.exe","/PID",str(identity["pid"]),"/T","/F"],timeout=30)
                need(process_identity(identity["pid"]) is None, "SOURCE_BRIDGE_STOP_FAILED")
            finally:
                self._held_source_bridge = False
        self.source_bridge_stopped = True

    def _create(self, key, *, passive=False):
        source = self.source_raw[key]
        component = "frontend" if key.endswith("/frontend") else "backend"
        image = self.plan["target_local_images"][component]["id"]
        profile = self.user_profile if key.endswith("/user_post_worker") else None
        document, transport, expected_env = clone_document(
            source, image, self.auth["operation_id"], mode="passive" if passive else "active", profile=profile)
        project, service = key.split("/")
        path = self.sidecar / "recipes" / (service + ("-passive" if passive else "-active") + ".json")
        self._assert_public_recipe(document, source)
        self._save(path, document)
        self.docker(["compose", "--project-name", project, "--project-directory", str(self.root / "windows"),
                     "-f", str(path), "up", "--no-start", "--no-deps", "--no-build", "--pull", "never", "--no-recreate", service],
                    env=transport, timeout=120)
        identifiers = self.docker(["ps", "-aq", "--no-trunc", "--filter",
            "label=com.docker.compose.project=" + project, "--filter",
            "label=com.docker.compose.service=" + service]).stdout.decode().split()
        need(len(identifiers) == 1 and CID.fullmatch(identifiers[0]), "TARGET_CREATE")
        cid = identifiers[0]
        self.created_candidates[cid] = {"key":key,"image":image,"name":source["Name"],
                                       "operation_id":self.auth["operation_id"]}
        row = self._inspect(cid)
        need(row["Name"] == source["Name"] and row["Image"] == image
             and row["Config"]["Labels"].get("iteam.hotfix0045.operation") == self.auth["operation_id"]
             and row["State"]["Running"] is False
             and row["HostConfig"]["RestartPolicy"] == {"Name": "no", "MaximumRetryCount": 0},
             "CREATED_TARGET_MISMATCH")
        need(environment(row) == expected_env, "TARGET_ENV_CHANGED")
        for field in ("Entrypoint", "Cmd", "User", "WorkingDir", "Healthcheck", "StopSignal", "StopTimeout"):
            need(row["Config"].get(field) == source["Config"].get(field), "TARGET_CONFIG_CHANGED")
        for field in ("ReadonlyRootfs", "CapDrop", "SecurityOpt", "MaskedPaths", "ReadonlyPaths",
                      "Memory", "MemoryReservation", "MemorySwap", "NanoCpus", "CpuShares", "CpuPeriod",
                      "CpuQuota", "PidsLimit", "ShmSize", "Tmpfs", "Init", "LogConfig"):
            need(row["HostConfig"].get(field) == source["HostConfig"].get(field), "TARGET_HOST_CONFIG_CHANGED")
        expected_networks = {NETWORK} if passive else set(source["NetworkSettings"]["Networks"])
        need(set(row["NetworkSettings"]["Networks"]) == expected_networks, "TARGET_NETWORK_CHANGED")
        if passive:
            need(row["Mounts"] == [], "PASSIVE_MOUNT_FORBIDDEN")
            env = environment(row)
            need(all(not v for k,v in env.items() if k.endswith(("API_KEY", "BOT_TOKEN", "ACCESS_TOKEN",
                     "API_HASH", "CREDENTIALS_FILE", "VECTOR_STORE_ID", "_SESSION"))), "PASSIVE_CREDENTIAL")
        else:
            expected_mounts = deepcopy(source["Mounts"])
            if profile:
                for mount in expected_mounts:
                    if mount["Destination"] == "/etc/iteam/user-post-runtime.json":
                        mount["Source"] = profile["path"]
            def safe_mounts(mounts):
                return sorted(({k:m.get(k) for k in ("Type","Name","Source","Destination","RW","Propagation")}
                               for m in mounts),key=lambda m:m["Destination"])
            need(safe_mounts(row["Mounts"]) == safe_mounts(expected_mounts), "TARGET_MOUNTS_CHANGED")
        self.known_targets[key] = {"id": cid, "image": image, "service": service, "project": project,
                                  "config_sha256": digest(semantic_config(row))}
        self.created_candidates.pop(cid)
        return self.known_targets[key]

    def install_passive(self):
        self.authorize()
        self._quiescence()
        need(self.checkpoint and self.restore_sha, "CHECKPOINT_RESTORE_REQUIRED")
        staging = self.sidecar / "package"
        staging.mkdir(exist_ok=False)
        for relative, expected in self.plan["package_files"].items():
            source, destination = self._path(relative, self.package), self._path(relative, staging)
            need(file_hash(source) == expected, "PACKAGE_CHANGED")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
        self.user_profile = self._user_profile()
        self.passive_ids = set()
        for key in ("iteam_windows_transfer/backend", "iteam_windows_transfer/frontend"):
            source = self.source_raw[key]
            row = self._inspect(source["Id"])
            need(row["State"]["Running"] is False and row["Image"] == source["Image"], "SOURCE_CORE_CHANGED")
            self.docker(["rm", source["Id"]])
            passive = self._create(key, passive=True)
            self.passive_ids.add(passive["id"])
            if key.endswith("/backend"):
                self.passive_id = passive["id"]
            self.docker(["start", passive["id"]])
        self._wait_ready("passive")
        self._verify_frontend_metadata()
        return self._proof("install_passive", {"package_installed": True,
            "passive_build_sha": TARGET_SHA, "business_ready": False, "database_read_only": True})

    def _verify_frontend_metadata(self):
        row = self._inspect(self.known_targets["iteam_windows_transfer/frontend"]["id"])
        values = environment(row)
        need(row["State"]["Running"] is True and values.get("BUILD_SHA") == TARGET_SHA
             and values.get("NEXT_PUBLIC_BUILD_SHA") == TARGET_SHA
             and set(row["NetworkSettings"]["Networks"]) == {NETWORK}, "FRONTEND_RUNTIME_METADATA")
        result = self.docker(["exec", self.passive_id, "python", "-B", "-c",
            "import urllib.request;o=urllib.request.build_opener(urllib.request.ProxyHandler({}));"
            "r=o.open('http://frontend:3000/login',timeout=5);assert r.status==200;"
            "assert 'text/html' in r.headers.get('Content-Type','');assert r.read(1);print('OK')"], timeout=15)
        need(result.stdout.strip() == b"OK", "PASSIVE_FRONTEND_NOT_READY")

    def _wait_ready(self, mode):
        key = "iteam_windows_transfer/backend"
        row = self.known_targets[key]
        code = ("import json,urllib.request; o=urllib.request.build_opener(urllib.request.ProxyHandler({}));"
                " b=json.load(o.open('http://127.0.0.1:8000/health/ready',timeout=5));"
                " print(json.dumps({k:b.get(k) for k in ('schema','database','redis','admission_mode',"
                "'admission_protocol','business_ready','build_sha','database_read_only')}))")
        end = self.clock() + min(60, self._remaining())
        while True:
            result = self.docker(["exec", row["id"], "python", "-B", "-c", code], check=False, timeout=10)
            if result.returncode == 0:
                value = parse(result.stdout)
                if (value.get("schema") == value.get("database") == value.get("redis") == "ok"
                    and value.get("admission_mode") == mode and value.get("admission_protocol") == 1
                    and value.get("business_ready") is (mode == "active")
                    and value.get("build_sha") == TARGET_SHA
                    and (mode != "passive" or value.get("database_read_only") in {None,True})):
                    if mode == "passive":
                        need(self._sql_to(self.pg_id, "SHOW default_transaction_read_only;") == "on",
                             "PASSIVE_DATABASE_FENCE_REQUIRED")
                        need(self._sql_to(self.pg_id, "SHOW transaction_read_only;") == "on",
                             "PASSIVE_TRANSACTION_READONLY_REQUIRED")
                    return value
            need(self.clock() < end, "READINESS_FAILED")
            time.sleep(0.5)

    def verify_passive_history(self):
        self.authorize()
        self._quiescence(passive=True)
        self._wait_ready("passive")
        result = self._kernel().compare_checkpoint(self.checkpoint, self.pg_id,
            self.source_plan["database_user"], self.source_plan["database"], SCHEMA,
            self._remaining(300), runner=self._kernel_runner, process_factory=self._popen, clock=self.clock)
        need(result["status"] == "MATCHED_CHECKPOINT" and result["revision"] == SCHEMA
             and self._security(self.pg_id) == self.security_before, "HISTORY_OR_SECURITY_CHANGED")
        self.comparison_sha = digest(result)
        self._save(self.sidecar / "comparison-proof.json", result)
        return self._proof("verify_passive_history", {"comparison_proof_sha256": self.comparison_sha,
            "history_unchanged": True, "queues_unchanged": True, "roles_acl_unchanged": True})

    def prepare_activation(self):
        self.authorize()
        self._quiescence(passive=True)
        need(self.comparison_sha and self._security(self.pg_id) == self.security_before, "COMPARISON_REQUIRED")
        self.docker(["stop", "--time", "210", *sorted(self.passive_ids)], timeout=240)
        for cid in self.passive_ids:
            row = self._inspect(cid)
            need(row["State"]["Running"] is False and row["State"].get("ExitCode") != 137
                 and row["State"].get("OOMKilled") is False, "PASSIVE_SHUTDOWN")
            self.docker(["rm", cid])
        self.known_targets = {}
        self.passive_id = None
        for key, source in self.source_raw.items():
            if key not in {"iteam_windows_transfer/backend", "iteam_windows_transfer/frontend"}:
                row = self._inspect(source["Id"])
                need(row["State"]["Running"] is False and row["Image"] == source["Image"], "SOURCE_CHANGED")
                self.docker(["rm", source["Id"]])
            self._create(key)
        self.runtime = {"version": 1, "operation_id": self.auth["operation_id"], "auth": self.auth,
            "plan_sha256": self.plan_sha, "package_sha256": self.package_sha,
            "applications": deepcopy(self.known_targets), "source_anchors": self.plan["source_anchors"],
            "plan_path": str(self.plan_path), "owner_path": str(self.owner_path),
            "owner_sha256": self.owner_sha256, "package": str(self.package),
            "approval_run_id": self.approval_run_id, "cosign": str(self.cosign)}
        self.runtime_path = self.sidecar / "runtime-binding.json"
        self._save(self.runtime_path, self.runtime)
        self.runtime_sha = file_hash(self.runtime_path)
        self._save(self.sidecar / "barrier.json", {"phase": "START_ALLOWED",
                   "binding_sha256": self.runtime_sha}, replace=True)
        self.activation_prepared = True
        return self._proof("prepare_activation", {"barrier": "START_ALLOWED"})

    def load_start_binding(self, path, expected_hash):
        need(type(expected_hash) is str and HEX.fullmatch(expected_hash), "BINDING_HASH")
        path = Path(path)
        need(path.resolve() == self.sidecar / "runtime-binding.json"
             and file_hash(path) == expected_hash, "RUNTIME_BINDING_CHANGED")
        value = parse(path.read_bytes())
        expected_keys={"version","operation_id","auth","plan_sha256","package_sha256","applications",
                       "source_anchors","plan_path","owner_path","owner_sha256","package","approval_run_id","cosign"}
        need(type(value)is dict and set(value)==expected_keys and type(value["version"])is int and value["version"]==1,"RUNTIME_BINDING_SCHEMA")
        need(value["auth"] == self.auth and value["plan_sha256"] == self.plan_sha
             and value["package_sha256"] == self.package_sha
             and value["operation_id"] == self.auth["operation_id"]
             and set(value["applications"]) == admission.APPLICATIONS, "RUNTIME_BINDING")
        self.runtime, self.runtime_sha, self.runtime_path = value, expected_hash, path
        rows=value["applications"]
        need(len({row.get("id") for row in rows.values()})==12,"RUNTIME_IDS")
        for key,row in rows.items():
            component="frontend" if key.endswith("/frontend") else "backend"
            need(type(row)is dict and set(row)=={"id","image","service","project","config_sha256"}
                 and CID.fullmatch(row.get("id","")) and HEX.fullmatch(row.get("config_sha256",""))
                 and row["image"]==self.plan["target_local_images"][component]["id"]
                 and row["project"]+"/"+row["service"]==key,"SIGNED_RUNTIME_ROLE_BINDING")
        self.old_xml=(self.sidecar/"source-task.xml").read_bytes()
        need(hashlib.sha256(self.old_xml).hexdigest()==self.plan["source_task_sha256"],"SOURCE_TASK_CHANGED")
        self._verify_registered_task(expected_hash)
        self.known_targets = deepcopy(rows)
        self.source_plan = parse((self.root / "windows/0045-plan.json").read_bytes())
        self.pg_id = self.plan["source_anchors"]["datastores"]["postgres"]["id"]
        barrier = parse((self.sidecar / "barrier.json").read_bytes())
        need(barrier["phase"] in {"START_ALLOWED", "READY"}
             and barrier["binding_sha256"] == expected_hash, "BARRIER")
        self.activation_prepared = True
        self._inventory()

    def _start_target(self, key, expected):
        row = self._inspect(expected["id"])
        need(row["Image"] == expected["image"]
             and row["Config"]["Labels"].get("iteam.hotfix0045.operation") == self.auth["operation_id"]
             and digest(semantic_config(row)) == expected["config_sha256"]
             and row["HostConfig"]["RestartPolicy"] == {"Name": "no", "MaximumRetryCount": 0},
             "TARGET_DRIFT")
        if not row["State"]["Running"]:
            self.startup_mutation_started = True
            self.docker(["start", row["Id"]])

    def start_ordered(self):
        self.authorize()
        need(self.runtime and self.activation_prepared, "ACTIVATION_REQUIRED")
        start_exact(self)
        return self._proof("start_ordered", {"applications_started": 12})

    def verify_active(self):
        self.authorize()
        current, rows = self._inventory()
        need(set(current["applications"]) == admission.APPLICATIONS, "TWELVE_REQUIRED")
        for key, safe in current["applications"].items():
            target = self.runtime["applications"][key]
            row = rows[key]
            need(safe["running"] and safe["id"] == target["id"] and safe["image"] == target["image"]
                 and digest(semantic_config(row)) == target["config_sha256"], "ACTIVE_DRIFT")
            env = environment(row)
            need(env.get("BUILD_SHA") == TARGET_SHA
                 and (key.endswith("/frontend") and env.get("NEXT_PUBLIC_BUILD_SHA") == TARGET_SHA
                      or not key.endswith("/frontend") and env.get("RUNTIME_ADMISSION_MODE") == "active"),
                 "ACTIVE_METADATA")
        self._wait_ready("active")
        need(self._sql_to(self.pg_id, "SELECT version_num FROM alembic_version;") == SCHEMA, "SCHEMA")
        # Use the exact literal read-only observer against the live owned backend.
        self.reader.deadline = time.monotonic() + 120
        queues = self.reader._queues(current["applications"]["iteam_windows_transfer/backend"])
        for (kind, role), (key, subscriptions) in admission.HEARTBEATS.items():
            matches = [r for r in queues["observations"] if r["kind"] == kind and r["role"] == role]
            need(len(matches) == 1, "HEARTBEAT")
            heartbeat = matches[0]
            need(heartbeat["build_sha"] == TARGET_SHA and heartbeat["queues"] == subscriptions
                 and 0 <= heartbeat["age_seconds"] <= 60
                 and heartbeat["observed_at"] >= utc(current["applications"][key]["started_at"]).timestamp(),
                 "NEW_GENERATION_HEARTBEAT")
        self.active_verified = True
        return self._proof("verify_active", {"applications": 12, "schema": SCHEMA,
            "business_ready": True, "new_generation_heartbeats": True,
            "frontend_metadata_verified": True, "datastores_unchanged": True, "network_unchanged": True})

    def _spawn_bridge(self):
        if getattr(self,"bridge_process",False) or self.bridge_child is not None:
            return
        script = self.sidecar/"package/scripts/hotfix_0045_windows_start.py"
        args = [self.plan["source_bridge"]["executable"],"-B",str(script),"--root",str(self.root),
            "--package",str(self.package),"--plan",str(self.plan_path),"--owner",str(self.owner_path),
            "--owner-sha256",self.owner_sha256,"--approval-run",str(self.approval_run_id),
            "--cosign",str(self.cosign),"--binding",str(self.runtime_path),
            "--binding-sha256",self.runtime_sha,"--bridge"]
        self.startup_mutation_started = True
        self.bridge_child = self._popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        end = self.clock()+self._remaining(60)
        path = self.sidecar/"bridge-state.json"
        while True:
            need(self.bridge_child.poll() is None, "NEW_BRIDGE_EXITED")
            if path.exists():
                state=parse(path.read_bytes());identity=process_identity(self.bridge_child.pid)
                need(identity is not None and state["process"]==identity
                     and state["binding_sha256"]==self.runtime_sha and state["ports"]==[3000,8000]
                     and state["script_sha256"]==file_hash(script), "NEW_BRIDGE_IDENTITY")
                self.new_bridge_identity=identity
                return
            need(self.clock()<end,"NEW_BRIDGE_NOT_READY")
            time.sleep(0.25)

    def _startup_arguments(self, binding_hash):
        script=self.sidecar/"package/scripts/hotfix_0045_windows_start.py"
        return subprocess.list2cmdline(["-B",str(script),"--root",str(self.root),"--package",str(self.package),
            "--plan",str(self.plan_path),"--owner",str(self.owner_path),"--owner-sha256",self.owner_sha256,
            "--approval-run",str(self.approval_run_id),"--cosign",str(self.cosign),
            "--binding",str(self.sidecar/"runtime-binding.json"),"--binding-sha256",binding_hash])

    @staticmethod
    def _xml_tree(node):
        return (node.tag,tuple(sorted(node.attrib.items())),(node.text or "").strip(),
                tuple(NativeBackend._xml_tree(child) for child in node))

    def _expected_task(self, binding_hash, *, enabled):
        root=ET.fromstring(self.old_xml.decode("utf-8-sig"))
        actions=root.findall("t:Actions/t:Exec",NS)
        need(len(actions)==1,"TASK_ACTION")
        command=actions[0].find("t:Command",NS)
        arguments=actions[0].find("t:Arguments",NS)
        need(command is not None and Path(command.text).name.lower()=="pythonw.exe"
             and Path(command.text).is_file() and arguments is not None
             and actions[0].findtext("t:WorkingDirectory",namespaces=NS)==str(self.root),"TASK_SOURCE_SEMANTICS")
        setting=root.find("t:Settings/t:Enabled",NS)
        need(setting is not None and setting.text=="true","SOURCE_TASK_ENABLED_REQUIRED")
        setting.text="true" if enabled else "false"
        arguments.text=self._startup_arguments(binding_hash)
        return root

    def _verify_registered_task(self, binding_hash, *, enabled=True):
        actual=ET.fromstring(self._task("export_live").decode("utf-8-sig"))
        need(self._xml_tree(actual)==self._xml_tree(self._expected_task(binding_hash,enabled=enabled)),
             "REGISTERED_TASK_BINDING_OR_SEMANTICS_CHANGED")

    def task_ready(self):
        self.authorize()
        need(self.active_verified,"ACTIVE_VERIFY_REQUIRED")
        # Register already-disabled XML: a logon trigger can never race validation.
        expected=self._expected_task(self.runtime_sha,enabled=False)
        path=self.sidecar/"task.xml"
        path.write_bytes(ET.tostring(expected,encoding="utf-8"))
        self._task("register",path)
        need(self._task("state").decode().strip()=="Disabled","TASK_MUST_STAY_DISABLED")
        self._verify_registered_task(self.runtime_sha,enabled=False)
        self.authorize()
        self._task("enable")
        need(self._task("state").decode().strip()=="Ready","TASK_READY_FAILED")
        self._verify_registered_task(self.runtime_sha,enabled=True)
        self._spawn_bridge()
        return self._proof("task_ready",{"task_state":"Ready","task_semantics_unchanged":True})

    def mark_ready(self):
        self.authorize()
        need(self.active_verified and self._task("state").decode().strip() == "Ready", "READY_GATE")
        self._save(self.sidecar / "barrier.json", {"phase": "READY", "binding_sha256": self.runtime_sha},
                   replace=True)
        return self._proof("mark_ready", {"barrier": "READY"})

    def _emergency_command(self, args, payload):
        apps = {r["id"] for r in self.plan["source_anchors"]["applications"].values()}
        apps |= {r["id"] for r in self.known_targets.values()}
        apps |= set(getattr(self,"emergency_owned_candidates",set()))
        reads=apps | set(self.created_candidates)
        stores = {r["id"] for r in self.plan["source_anchors"]["datastores"].values()}
        if args[:3] == [DOCKER, "--context", "desktop-linux"]:
            tail = args[3:]
            if tail[:1] == ["inspect"]:
                need(payload is None and len(tail) >= 2 and all(cid in reads|stores for cid in tail[1:]), "EMERGENCY_TARGET");return
            if tail[:3] == ["stop", "--time", "210"]:
                need(payload is None and len(tail)>3 and all(cid in apps for cid in tail[3:]), "EMERGENCY_TARGET");return
            if tail == ["network", "inspect", NETWORK] and payload is None:
                return
            if tail[:1] == ["ps"] and payload is None:
                self._docker_guard(tail,None);return
            database, user = self.source_plan["database"], self.source_plan["database_user"]
            exact = ["exec","-i",self.pg_id,"psql","-XqAt","--no-password","--set=ON_ERROR_STOP=1",
                     "--username="+user,"--dbname="+database]
            write = ('SET default_transaction_read_only=off;ALTER DATABASE "'+database+'" SET default_transaction_read_only=on;').encode()
            read = b"BEGIN READ ONLY;SHOW default_transaction_read_only;ROLLBACK;"
            need(tail == exact and payload in {write,read}, "EMERGENCY_COMMAND");return
        if args[:2]==["taskkill.exe","/PID"] and payload is None:
            source=self.plan["source_bridge"]
            child=getattr(self,"bridge_child",None)
            source_match=(self._held_source_bridge and args==["taskkill.exe","/PID",str(source["pid"]),"/T","/F"]
                          and process_identity(source["pid"])=={k:source[k] for k in ("pid","created_ticks","executable")})
            child_match=(child is not None and child.poll() is None
                         and args==["taskkill.exe","/PID",str(child.pid),"/T","/F"])
            need(source_match or child_match,"EMERGENCY_PROCESS_SCOPE");return
        prefix = "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
        allowed = {prefix+"Disable-ScheduledTask -TaskName $env:ITEAM_TASK|Out-Null",
                   prefix+"$t=Get-ScheduledTask -TaskName $env:ITEAM_TASK;[Console]::Write([string]$t.State)"}
        need(args[:4] == ["powershell.exe","-NoProfile","-NonInteractive","-Command"]
             and len(args)==5 and args[4] in allowed and payload is None, "EMERGENCY_COMMAND")

    def emergency(self, reason):
        need(self.auth is not None and type(reason)is str and re.fullmatch(r"[A-Z0-9_]{1,160}",reason),"EMERGENCY_SCOPE")
        need(self.emergency_until is None,"EMERGENCY_ALREADY_ATTEMPTED")
        self.emergency_until=self.clock()+600
        self.emergency_owned_candidates=set()
        errors=[]
        values={k:False for k in ("barrier_blocked","task_disabled","applications_stopped",
                "database_read_only","datastores_unchanged","network_unchanged","owned_startup_tree_contained")}
        try:
            self._save(self.sidecar/"barrier.json",{"phase":"BLOCKED","binding_sha256":getattr(self,"runtime_sha",digest(self.auth))},replace=True)
            original=self.root/"windows/0045-admission.json"
            self._save(original,{"phase":"BLOCKED","release_sha":SOURCE_SHA},replace=True)
            need(parse((self.sidecar/"barrier.json").read_bytes())["phase"]=="BLOCKED"
                 and parse(original.read_bytes())=={"phase":"BLOCKED","release_sha":SOURCE_SHA},"BARRIER_READBACK")
            values["barrier_blocked"]=True
        except Exception:errors.append("BARRIERS_UNCONFIRMED")
        try:
            self._task("disable")
            values["task_disabled"]=self._task("state").decode().strip()=="Disabled"
        except Exception:errors.append("TASK_UNCONFIRMED")
        try:
            source=self.plan["source_bridge"]
            with held_process(source["pid"]) as identity:
                if identity is not None:
                    need(identity=={k:source[k] for k in ("pid","created_ticks","executable")},"SOURCE_BRIDGE_CHANGED")
                    self._held_source_bridge=True
                    try:
                        self._run(["taskkill.exe","/PID",str(source["pid"]),"/T","/F"],timeout=30)
                        need(process_identity(source["pid"])is None,"SOURCE_BRIDGE_REMAINS")
                    finally:self._held_source_bridge=False
            child=self.bridge_child
            if child is not None and child.poll()is None:
                self._run(["taskkill.exe","/PID",str(child.pid),"/T","/F"],timeout=30)
                child.wait(timeout=self._remaining(10))
            need(child is None or child.poll()is not None,"STARTUP_TREE_REMAINS")
            values["owned_startup_tree_contained"]=True
        except Exception:errors.append("OWNED_BRIDGE_TREE_UNCONFIRMED")
        # Contain every proven owned process independently. Unknown discovery or
        # one failed inspect must never prevent attempts on the other known writers.
        owned={row["id"]:{"key":key,"image":row["image"]}
               for key,row in self.plan["source_anchors"]["applications"].items()}
        owned.update({row["id"]:{"key":key,"image":row["image"]}
                      for key,row in self.known_targets.items()})
        for cid,candidate in self.created_candidates.items():
            if cid in self.removed_ids:continue
            try:
                row=self._inspect(cid)
                need(row["Image"]==candidate["image"] and row["Name"]==candidate["name"]
                     and row["Config"]["Labels"].get("iteam.hotfix0045.operation")==self.auth["operation_id"]
                     and row["Config"]["Labels"].get("com.docker.compose.project")+"/"+
                         row["Config"]["Labels"].get("com.docker.compose.service")==candidate["key"],
                     "CANDIDATE_OWNERSHIP")
                self.emergency_owned_candidates.add(cid)
                owned[cid]={"key":candidate["key"],"image":candidate["image"]}
            except Exception:errors.append("CANDIDATE_OWNERSHIP_UNCONFIRMED")
        for cid,expected in owned.items():
            if cid in self.removed_ids:continue
            try:
                row=self._inspect(cid)
                labels=row["Config"]["Labels"]
                need(row["Image"]==expected["image"] and labels.get("com.docker.compose.project")+"/"+
                     labels.get("com.docker.compose.service")==expected["key"],"OWNED_APPLICATION_CHANGED")
                if row["State"]["Running"]:
                    self.docker(["stop","--time","210",cid],timeout=240)
                need(self._inspect(cid)["State"]["Running"]is False,"OWNED_STOP_UNCONFIRMED")
            except Exception:errors.append("OWNED_APPLICATION_STOP_UNCONFIRMED")
        current={}
        try:
            for project,services in admission.PROJECTS.items():
                allowed=set(services)|({"postgres","redis"} if project=="iteam_windows_transfer" else set())
                ids=self.docker(["ps","-aq","--no-trunc","--filter","label=com.docker.compose.project="+project]).stdout.decode().split()
                need(len(ids)==len(set(ids)) and all(CID.fullmatch(cid) for cid in ids),"EMERGENCY_INVENTORY")
                for cid in ids:
                    # No generic inspect error means absent. Every listed ID requires real proof.
                    result=self.docker(["inspect",cid],check=False)
                    need(result.returncode==0,"EMERGENCY_INSPECT_UNCONFIRMED")
                    rows=parse(result.stdout);need(type(rows)is list and len(rows)==1,"EMERGENCY_INSPECT_UNCONFIRMED")
                    row=rows[0];safe=WindowsReader._safe_row(row)
                    key=safe["project"]+"/"+safe["service"]
                    need(safe["project"]==project and safe["service"]in allowed and key not in current,"EMERGENCY_UNKNOWN_SERVICE")
                    if safe["service"] in {"postgres","redis"}:
                        need(safe==self.plan["source_anchors"]["datastores"][safe["service"]],"DATASTORE_CHANGED")
                        continue
                    source=self.plan["source_anchors"]["applications"][key]
                    target=self.known_targets.get(key)
                    candidate=self.created_candidates.get(cid)
                    source_ok=safe["id"]==source["id"] and safe["image"]==source["image"]
                    target_ok=(target is not None and safe["id"]==target["id"] and safe["image"]==target["image"]
                               and row["Config"]["Labels"].get("iteam.hotfix0045.operation")==self.auth["operation_id"])
                    candidate_ok=(candidate is not None and candidate["key"]==key
                                  and safe["image"]==candidate["image"] and row["Name"]==candidate["name"]
                                  and row["Config"]["Labels"].get("iteam.hotfix0045.operation")==self.auth["operation_id"])
                    need(source_ok or target_ok or candidate_ok,"EMERGENCY_UNKNOWN_APPLICATION")
                    if candidate_ok:self.emergency_owned_candidates.add(cid)
                    current[key]=safe
            for key,source in self.plan["source_anchors"]["applications"].items():
                if key not in current:
                    need(source["id"]in self.removed_ids,"APPLICATION_DISAPPEARED")
                    target=self.known_targets.get(key)
                    need(target is None or target["id"]in self.removed_ids,"TARGET_DISAPPEARED")
            for row in current.values():
                if row["running"]:self.docker(["stop","--time","210",row["id"]],timeout=240)
            for row in current.values():
                actual=self._inspect(row["id"])
                need(actual["State"]["Running"]is False,"APPLICATION_STOP_UNCONFIRMED")
            values["applications_stopped"]=True
        except Exception:errors.append("APPLICATION_INVENTORY_OR_STOP_UNCONFIRMED")
        try:
            database,user=self.source_plan["database"],self.source_plan["database_user"]
            need(IDENT.fullmatch(database) and IDENT.fullmatch(user),"DATABASE_IDENTITY")
            args=[DOCKER,"--context","desktop-linux","exec","-i",self.pg_id,"psql","-XqAt",
                  "--no-password","--set=ON_ERROR_STOP=1","--username="+user,"--dbname="+database]
            write=('SET default_transaction_read_only=off;ALTER DATABASE "'+database+'" SET default_transaction_read_only=on;').encode()
            self._run(args,input=write,timeout=20)
            result=self._run(args,input=b"BEGIN READ ONLY;SHOW default_transaction_read_only;ROLLBACK;",timeout=20)
            values["database_read_only"]=result.stdout.strip()==b"on"
        except Exception:errors.append("DATABASE_FENCE_UNCONFIRMED")
        try:
            stores=self.plan["source_anchors"]["datastores"]
            for expected in stores.values():need(WindowsReader._safe_row(self._inspect(expected["id"]))==expected,"DATASTORE_CHANGED")
            values["datastores_unchanged"]=True
            network=parse(self.docker(["network","inspect",NETWORK]).stdout)[0]
            expected=self.plan["source_anchors"]["core_network"]
            allowed={r["id"] for r in current.values()}|{r["id"] for r in stores.values()}
            # Unknown or unconfirmed observer members never count as preserved topology.
            need({k:network[k] for k in expected}==expected and set(network["Containers"])<=allowed,"NETWORK_MEMBERS_CHANGED")
            values["network_unchanged"]=True
        except Exception:errors.append("ANCHORS_OR_NETWORK_MEMBERS_UNCONFIRMED")
        if self.temporary or self.kernel_temporary or self.restore_b is not None:
            errors.append("OWNED_TEMPORARY_CLEANUP_UNCONFIRMED")
        if self.created_candidates and not set(self.created_candidates)<=self.emergency_owned_candidates:
            errors.append("CREATED_CANDIDATE_OWNERSHIP_UNCONFIRMED")
        errors=sorted(set(errors))
        return {"status":"CONTAINED" if all(values.values())and not errors else "PARTIAL_REVIEW_REQUIRED",
                "binding_sha256":digest(self.auth),"emergency_containment_seconds":600,**values,"errors":errors}
