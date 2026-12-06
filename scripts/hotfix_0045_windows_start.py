"""Exact-ID 0515 startup primitives. Import performs no IO or native actions.

Restart never recreates a container. Every invocation requires a new successful
owner/official authorization; READY is a state marker, never a lifetime grant.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path

TARGET = "0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9"
ID = re.compile(r"[0-9a-f]{64}\Z")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}\Z")


class StartError(RuntimeError):
    pass


def need(value, code):
    if not value:
        raise StartError("HOTFIX0045_START_" + code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def environment(row):
    entries = row.get("Config", {}).get("Env")
    need(type(entries) is list and len(entries) <= 512, "ENV_INVALID")
    result = {}
    for entry in entries:
        need(type(entry) is str and "=" in entry and len(entry) <= 65536, "ENV_INVALID")
        key, value = entry.split("=", 1)
        need(ENV.fullmatch(key) and key not in result and "\x00" not in value
             and not key.upper().startswith("DOCKER_"), "ENV_INVALID")
        result[key] = value
    return result


def semantic_config(row):
    """Hash private values, never return or print their plaintext."""
    config = deepcopy(row["Config"])
    config.pop("Hostname", None)
    config.pop("Image", None)
    config["Env"] = digest(environment(row))
    host = deepcopy(row["HostConfig"])
    host.pop("ContainerIDFile", None)
    networks = {}
    for name, value in row["NetworkSettings"]["Networks"].items():
        aliases = [a for a in (value.get("Aliases") or [])
                   if a not in {row["Id"], row["Id"][:12]}]
        networks[name] = {"aliases": sorted(aliases), "gw_priority": value.get("GwPriority", 0)}
    mounts = [{k: m.get(k) for k in ("Type", "Name", "Source", "Destination", "RW", "Propagation")}
              for m in row["Mounts"]]
    return {"config": config, "host": host, "mounts": mounts, "networks": networks}


def _validated_environment(source, image, operation_id, *, mode='active', profile=None):
    """Positive CLI grammar; unsupported nondefault source fields deny before removal."""
    need(mode in {'active', 'passive'} and IMAGE.fullmatch(image), 'CLONE_SCOPE')
    need(ID.fullmatch(source.get('Id', '')), 'CLONE_SOURCE_ID')
    config, host = (source['Config'], source['HostConfig'])
    labels = config.get('Labels') or {}
    service = labels.get('com.docker.compose.service')
    need(service in {'backend', 'frontend', 'publication_worker', 'publication_control_worker', 'publication_scheduler', 'metrics_worker', 'marketing_experiments_worker', 'user_post_worker', 'studio_wordpress_worker', 'ai_worker', 'ai_control_worker', 'ai_scheduler'}, 'SERVICE')
    need(mode != 'passive' or service in {'backend', 'frontend'}, 'PASSIVE_CORE_ONLY')
    name = source.get('Name', '').lstrip('/')
    need(NAME.fullmatch(name), 'NAME')
    allowed_config = {'Hostname', 'Domainname', 'User', 'AttachStdin', 'AttachStdout', 'AttachStderr', 'ExposedPorts', 'Tty', 'OpenStdin', 'StdinOnce', 'Env', 'Cmd', 'Healthcheck', 'ArgsEscaped', 'Image', 'Volumes', 'WorkingDir', 'Entrypoint', 'OnBuild', 'Labels', 'StopSignal', 'StopTimeout', 'Shell', 'NetworkDisabled', 'MacAddress'}
    need(set(config) <= allowed_config and (not config.get('OnBuild')) and (not config.get('Shell')) and (not config.get('ArgsEscaped')) and (not config.get('NetworkDisabled')) and (not config.get('MacAddress')) and (not config.get('Tty')) and (not config.get('OpenStdin')) and (not config.get('StdinOnce')), 'CONFIG_UNSUPPORTED')
    supported = {'Binds', 'LogConfig', 'NetworkMode', 'PortBindings', 'RestartPolicy', 'AutoRemove', 'VolumeDriver', 'VolumesFrom', 'ConsoleSize', 'CapAdd', 'CapDrop', 'CgroupnsMode', 'Dns', 'DnsOptions', 'DnsSearch', 'ExtraHosts', 'GroupAdd', 'IpcMode', 'Cgroup', 'Links', 'OomScoreAdj', 'PidMode', 'Privileged', 'PublishAllPorts', 'ReadonlyRootfs', 'SecurityOpt', 'UTSMode', 'UsernsMode', 'ShmSize', 'Runtime', 'Isolation', 'CpuShares', 'Memory', 'NanoCpus', 'CgroupParent', 'BlkioWeight', 'CpuPeriod', 'CpuQuota', 'CpuRealtimePeriod', 'CpuRealtimeRuntime', 'CpusetCpus', 'CpusetMems', 'Devices', 'DeviceCgroupRules', 'DeviceRequests', 'MemoryReservation', 'MemorySwap', 'MemorySwappiness', 'OomKillDisable', 'PidsLimit', 'Ulimits', 'CpuCount', 'CpuPercent', 'IOMaximumIOps', 'IOMaximumBandwidth', 'MaskedPaths', 'ReadonlyPaths', 'Mounts', 'Tmpfs', 'Init', 'ContainerIDFile', 'Annotations', 'StorageOpt', 'Sysctls', 'WindowsMaximumCPUCount', 'WindowsMaximumCPUShares', 'WindowsMaximumIOBandwidth', 'WindowsMaximumIOps'}
    need(set(host) <= supported, 'HOST_FIELD_UNSUPPORTED')
    nondefault_forbidden = {'AutoRemove', 'VolumeDriver', 'VolumesFrom', 'CapAdd', 'Dns', 'DnsOptions', 'DnsSearch', 'ExtraHosts', 'GroupAdd', 'Cgroup', 'Links', 'OomScoreAdj', 'PidMode', 'Privileged', 'PublishAllPorts', 'UTSMode', 'UsernsMode', 'CgroupParent', 'BlkioWeight', 'CpuRealtimePeriod', 'CpuRealtimeRuntime', 'CpusetMems', 'Devices', 'DeviceCgroupRules', 'DeviceRequests', 'MemorySwappiness', 'OomKillDisable', 'Ulimits', 'CpuCount', 'CpuPercent', 'IOMaximumIOps', 'IOMaximumBandwidth', 'ContainerIDFile', 'Annotations', 'StorageOpt', 'Sysctls', 'WindowsMaximumCPUCount', 'WindowsMaximumCPUShares', 'WindowsMaximumIOBandwidth', 'WindowsMaximumIOps'}
    need(all((not host.get(k) for k in nondefault_forbidden)), 'HOST_OPTION_UNSUPPORTED')
    need(host.get('IpcMode') in {'private', ''} and host.get('CgroupnsMode') in {'private', ''} and (host.get('Runtime') in {'runc', ''}) and (host.get('Isolation') in {'default', ''}), 'HOST_NAMESPACE_UNSUPPORTED')
    env = environment(source)
    need(env.get('AI_AUTOMATION_ENABLED', 'false').lower() in {'false', '0'}, 'AUTOMATION')
    env.update({'BUILD_SHA': TARGET, 'RUNTIME_ADMISSION_MODE': mode, 'AI_AUTOMATION_ENABLED': 'false'})
    if service == 'frontend':
        env.update({'BUILD_SHA': TARGET, 'NEXT_PUBLIC_BUILD_SHA': TARGET})
    if mode == 'passive':
        for key in list(env):
            if key.endswith(('API_KEY', 'BOT_TOKEN', 'ACCESS_TOKEN', 'API_HASH', 'CREDENTIALS_FILE', 'VECTOR_STORE_ID', '_SESSION')):
                env[key] = ''
            if key.endswith(('_PUBLISHING_ENABLED', '_METRICS_ENABLED')):
                env[key] = 'false'
        env.update({'METRICS_SYNC_ENABLED': 'false', 'STUDIO_WORDPRESS_PRODUCTION_ENABLED': 'false', 'STUDIO_WEBSITE_SANDBOX_ENABLED': 'false', 'OPENAI_AGENTS_DISABLE_TRACING': 'true'})
    if profile is not None:
        need(service == 'user_post_worker' and mode == 'active' and (type(profile) is dict) and (set(profile) == {'path', 'sha256'}), 'PROFILE')
        env['USER_POST_PROFILE_SHA256'] = profile['sha256']
    networks = source['NetworkSettings']['Networks']
    need(type(networks) is dict and networks, 'NETWORKS')
    core = 'iteam_windows_transfer_default'
    need(core in networks and all((NAME.fullmatch(k) for k in networks)), 'NETWORKS')
    primary = core if mode == 'passive' else host.get('NetworkMode')
    need(primary in networks, 'NETWORK_MODE')
    if host.get('ReadonlyRootfs'):
        pass
    if host.get('Init'):
        pass
    for key in host.get('CapDrop') or []:
        need(key == 'ALL', 'CAPABILITIES')
    for key in host.get('SecurityOpt') or []:
        need(key in {'no-new-privileges', 'no-new-privileges:true'}, 'SECURITY')
    for field, flag in (('Memory', '--memory'), ('MemoryReservation', '--memory-reservation'), ('MemorySwap', '--memory-swap'), ('NanoCpus', '--cpus'), ('CpuShares', '--cpu-shares'), ('CpuPeriod', '--cpu-period'), ('CpuQuota', '--cpu-quota'), ('PidsLimit', '--pids-limit'), ('ShmSize', '--shm-size')):
        val = host.get(field)
        if val not in (None, 0):
            need(type(val) is int and val > 0, 'RESOURCE')
    for key, val in (host.get('Tmpfs') or {}).items():
        need(type(key) is str and key.startswith('/') and (',' not in key) and (type(val) is str) and ('\x00' not in val), 'TMPFS')
    if config.get('User'):
        pass
    if config.get('WorkingDir'):
        pass
    if config.get('Domainname'):
        pass
    hostname = config.get('Hostname')
    if hostname and hostname not in {source['Id'], source['Id'][:12]}:
        need(NAME.fullmatch(hostname), 'HOSTNAME')
    for key, val in labels.items():
        need(type(key) is str and type(val) is str and ('=' not in key) and ('\x00' not in val), 'LABEL')
        if not key.startswith('org.opencontainers.image.'):
            pass
    for key in sorted(env):
        if key.lower() in {'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'}:
            need(env[key] in {'', '*', '127.0.0.1,localhost'}, 'PROXY')
    if mode == 'active':
        for mount in source['Mounts']:
            need(mount.get('Type') in {'bind', 'volume'}, 'MOUNT_TYPE')
            src = mount.get('Name') if mount['Type'] == 'volume' else mount.get('Source')
            dst = mount.get('Destination')
            if service == 'user_post_worker' and dst == '/etc/iteam/user-post-runtime.json':
                need(profile is not None, 'PROFILE_REQUIRED')
                src = profile['path']
            need(type(src) is str and type(dst) is str and dst.startswith('/') and (',' not in src) and (',' not in dst), 'MOUNT')
            value = 'type=' + mount['Type'] + ',src=' + src + ',dst=' + dst
            if mount.get('RW') is False:
                value += ',readonly'
            elif mount['Type'] == 'bind':
                need(False, 'WRITABLE_BIND')
    for target, mappings in (host.get('PortBindings') or {}).items():
        need(re.fullmatch('[0-9]+/(tcp|udp)', target), 'PORT')
        for item in mappings:
            need(item.get('HostIp') == '127.0.0.1' and str(item.get('HostPort')) in {'3000', '8000'}, 'LOOPBACK_PORT')
    log = host.get('LogConfig') or {}
    need(set(log) <= {'Type', 'Config'}, 'LOG_CONFIG')
    if log.get('Type'):
        need(log['Type'] in {'json-file', 'local'}, 'LOG_DRIVER')
        for key, val in (log.get('Config') or {}).items():
            need(key in {'max-size', 'max-file'} and type(val) is str, 'LOG_OPTION')
    health = config.get('Healthcheck')
    if health:
        need(type(health) is dict and set(health) <= {'Test', 'Interval', 'Timeout', 'StartPeriod', 'StartInterval', 'Retries'} and (type(health.get('Test')) is list), 'HEALTHCHECK')
        test = health['Test']
        if test == ['NONE']:
            pass
        else:
            need(test and test[0] == 'CMD-SHELL' and (len(test) == 2), 'EXEC_HEALTHCHECK_UNSUPPORTED')
            for field, flag in (('Interval', '--health-interval'), ('Timeout', '--health-timeout'), ('StartPeriod', '--health-start-period'), ('StartInterval', '--health-start-interval')):
                if health.get(field):
                    pass
            if health.get('Retries'):
                pass
    if config.get('StopSignal'):
        pass
    if config.get('StopTimeout') is not None:
        pass
    entry = config.get('Entrypoint') or []
    cmd = config.get('Cmd') or []
    need(type(entry) is list and type(cmd) is list and (len(entry) <= 1) and all((type(v) is str and '\x00' not in v for v in entry + cmd)), 'ENTRYPOINT')
    if entry:
        pass
    return env



def clone_document(source, image, operation_id, *, mode="active", profile=None):
    """Use standard Compose JSON so exec-form health checks remain exec-form."""
    inspected = deepcopy(source)
    health = inspected["Config"].pop("Healthcheck", None)
    values = _validated_environment(inspected, image, operation_id, mode=mode, profile=profile)
    config, host = source["Config"], source["HostConfig"]
    labels = config.get("Labels") or {}
    service = labels["com.docker.compose.service"]
    project = labels["com.docker.compose.project"]
    spec = {"image": image, "container_name": source["Name"].lstrip("/"), "restart": "no",
            "read_only": bool(host.get("ReadonlyRootfs")), "entrypoint": config.get("Entrypoint"),
            "command": config.get("Cmd"), "labels": {
                k: v for k, v in labels.items()
                if not k.startswith(("com.docker.compose.", "org.opencontainers.image."))}}
    spec["labels"]["iteam.hotfix0045.operation"] = operation_id
    for original, field in (("User", "user"), ("WorkingDir", "working_dir"),
                            ("Domainname", "domainname"), ("StopSignal", "stop_signal")):
        if config.get(original):
            spec[field] = config[original]
    if config.get("StopTimeout") is not None:
        spec["stop_grace_period"] = str(config["StopTimeout"]) + "s"
    hostname = config.get("Hostname")
    if hostname and hostname not in {source["Id"], source["Id"][:12]}:
        spec["hostname"] = hostname
    for original, field in (("Memory", "mem_limit"), ("MemoryReservation", "mem_reservation"),
                            ("MemorySwap", "memswap_limit"), ("CpuShares", "cpu_shares"),
                            ("CpuPeriod", "cpu_period"), ("CpuQuota", "cpu_quota"),
                            ("PidsLimit", "pids_limit"), ("ShmSize", "shm_size")):
        if host.get(original) not in (0, None):
            spec[field] = host[original]
    if host.get("NanoCpus"):
        spec["cpus"] = host["NanoCpus"] / 1000000000
    for original, field in (("Init", "init"), ("CapDrop", "cap_drop"), ("SecurityOpt", "security_opt")):
        if host.get(original):
            spec[field] = host[original]
    if host.get("Tmpfs"):
        spec["tmpfs"] = [key + ":" + val for key, val in sorted(host["Tmpfs"].items())]
    networks, attached = {}, {}
    selected = source["NetworkSettings"]["Networks"]
    if mode == "passive":
        selected = {"iteam_windows_transfer_default": selected["iteam_windows_transfer_default"]}
    for index, (name, data) in enumerate(sorted(selected.items())):
        alias = "n" + str(index)
        networks[alias] = {"external": True, "name": name}
        aliases = [item for item in data.get("Aliases") or []
                   if item not in {source["Id"], source["Id"][:12]}]
        need(all(NAME.fullmatch(item) for item in aliases), "NETWORK_ALIAS")
        attached[alias] = {"aliases": aliases}
        priority = data.get("GwPriority", 0)
        need(type(priority) is int and 0 <= priority <= 1, "NETWORK_PRIORITY")
        if priority and mode == "active":
            attached[alias]["gw_priority"] = priority
    spec["networks"] = attached
    volumes, mounts = {}, []
    if mode == "active":
        for index, mount in enumerate(source["Mounts"]):
            kind, target = mount["Type"], mount["Destination"]
            if kind == "volume":
                alias = "v" + str(index)
                volumes[alias] = {"external": True, "name": mount["Name"]}
                src = alias
            else:
                src = mount["Source"]
                if service == "user_post_worker" and target == "/etc/iteam/user-post-runtime.json":
                    src = profile["path"]
            mounts.append({"type": kind, "source": src, "target": target,
                           "read_only": mount["RW"] is False})
    if mounts:
        spec["volumes"] = mounts
    ports = []
    for target, mappings in (host.get("PortBindings") or {}).items():
        number, protocol = target.split("/")
        for item in mappings:
            ports.append({"target": int(number), "published": item["HostPort"],
                          "host_ip": "127.0.0.1", "protocol": protocol})
    if ports:
        spec["ports"] = ports
    if health:
        need(type(health) is dict and set(health) <= {
            "Test", "Interval", "Timeout", "StartPeriod", "StartInterval", "Retries"}
            and type(health.get("Test")) is list and health["Test"]
            and health["Test"][0] in {"CMD", "CMD-SHELL", "NONE"}
            and all(type(item) is str for item in health["Test"]), "HEALTHCHECK")
        spec["healthcheck"] = {"test": health["Test"]}
        for original, field in (("Interval", "interval"), ("Timeout", "timeout"),
                                ("StartPeriod", "start_period"), ("StartInterval", "start_interval")):
            if health.get(original):
                need(type(health[original]) is int and health[original] > 0, "HEALTHCHECK")
                spec["healthcheck"][field] = str(health[original]) + "ns"
        if health.get("Retries"):
            need(type(health["Retries"]) is int and health["Retries"] > 0, "HEALTHCHECK")
            spec["healthcheck"]["retries"] = health["Retries"]
    log = host.get("LogConfig") or {}
    if log.get("Type"):
        spec["logging"] = {"driver": log["Type"], "options": log.get("Config") or {}}
    def literal(value):
        if type(value) is str:
            return value.replace("$", "$$")
        if type(value) is list:
            return [literal(item) for item in value]
        if type(value) is dict:
            return {key: literal(item) for key, item in value.items()}
        return value
    document = literal({"name": project, "services": {service: spec}, "networks": networks})
    if volumes:
        document["volumes"] = literal(volumes)
    transport, references = {}, {}
    for key, value in values.items():
        name = "ITEAM_HF_" + hashlib.sha256((service + ":" + key).encode()).hexdigest().upper()
        transport[name] = value
        references[key] = "$" + "{" + name + "?required}"
    document["services"][service]["environment"] = references
    return document, transport, values


def start_exact(backend):
    """Only existing target IDs; the backend performs every identity/auth check."""
    groups = ({"backend", "frontend"}, {"publication_worker", "publication_control_worker"},
              {"metrics_worker", "marketing_experiments_worker", "user_post_worker",
               "studio_wordpress_worker"}, {"publication_scheduler"},
              {"ai_worker", "ai_control_worker"}, {"ai_scheduler"})
    started = set()
    for group in groups:
        backend.authorize()
        for key, row in backend.runtime["applications"].items():
            if row["service"] in group:
                backend._start_target(key, row)
                started.add(key)
        if "backend" in group:
            backend._wait_ready("active")
    need(len(started) == 12, "TWELVE_REQUIRED")



@contextmanager
def held_process(pid):
    """Existing owned-process FILETIME identity, with no command-line/secret read."""
    import ctypes
    from ctypes import wintypes
    need(type(pid) is int and pid > 0, "PROCESS_ID")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(4096, False, pid)
    if not handle:
        # Only the documented nonexistent-PID result proves absence. Access
        # denied and every other query failure remain explicitly unconfirmed.
        need(ctypes.get_last_error()==87,"PROCESS_IDENTITY_UNCONFIRMED")
        yield None
        return
    try:
        code = wintypes.DWORD()
        need(kernel.GetExitCodeProcess(handle, ctypes.byref(code)), "PROCESS_IDENTITY")
        if code.value != 259:
            yield None
            return
        times = [wintypes.FILETIME() for _ in range(4)]
        need(kernel.GetProcessTimes(handle, *map(ctypes.byref,times)), "PROCESS_IDENTITY")
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        need(kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)), "PROCESS_IDENTITY")
        yield {"pid":pid,"created_ticks":times[0].dwHighDateTime << 32 | times[0].dwLowDateTime,
                "executable":str(Path(buffer.value).resolve())}
    finally:
        kernel.CloseHandle(handle)


def process_identity(pid):
    with held_process(pid) as identity:
        return identity


BRIDGE_REMOTE = r"""
import socket,sys,threading
p=int(sys.argv[1]);assert p in (3000,8000)
s=socket.create_connection((('frontend' if p==3000 else '127.0.0.1'),p),timeout=10);s.settimeout(90)
def feed():
 try:
  while True:
   data=sys.stdin.buffer.read1(65536)
   if not data:break
   s.sendall(data)
 except Exception:pass
 finally:
  try:s.shutdown(socket.SHUT_WR)
  except OSError:pass
threading.Thread(target=feed,daemon=True).start()
try:
 while True:
  data=s.recv(65536)
  if not data:break
  sys.stdout.buffer.write(data);sys.stdout.buffer.flush()
except Exception:pass
finally:s.close()
"""


def serve_bound(backend):
    """A running authorized bridge may continue; a new invocation must freshly authorize."""
    import os,socket,socketserver,subprocess,threading,time
    from hotfix_0045_windows_reader import parse
    docker = r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"
    live = {}; lock = threading.Lock(); stop = threading.Event()
    targets = backend.runtime["applications"]
    selected = {port:targets["iteam_windows_transfer/"+("backend" if port==8000 else "frontend")]
                for port in (3000,8000)}
    generation = {}
    def inspect(row):
        value = subprocess.run([docker,"--context","desktop-linux","inspect",row["id"]],
            env=backend._host_env(),capture_output=True,timeout=5,check=False,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        need(value.returncode==0 and len(value.stdout)<=16*1024*1024,"BRIDGE_LOCAL_IDENTITY")
        data=parse(value.stdout)
        need(type(data)is list and len(data)==1,"BRIDGE_LOCAL_IDENTITY")
        actual=data[0]
        need(actual["Id"]==row["id"] and actual["Image"]==row["image"]
             and actual["State"]["Running"] is True
             and digest(semantic_config(actual))==row["config_sha256"]
             and actual["HostConfig"]["RestartPolicy"]=={"Name":"no","MaximumRetryCount":0},
             "BRIDGE_LOCAL_IDENTITY")
        return actual["State"]["StartedAt"]
    for port,row in selected.items():
        generation[port]=inspect(row)
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            if stop.is_set() or not self.server.slots.acquire(blocking=False):return
            child=None;feed=None
            try:
                need(inspect(self.server.row)==generation[self.server.port],"BRIDGE_GENERATION")
                child=subprocess.Popen([docker,"--context","desktop-linux","exec","-i",
                    targets["iteam_windows_transfer/backend"]["id"],"python","-u","-c",BRIDGE_REMOTE,str(self.server.port)],
                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                    env=backend._host_env(),creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                with lock:live[child.pid]=child
                self.request.settimeout(90)
                def upload():
                    try:
                        while not stop.is_set():
                            data=self.request.recv(65536)
                            if not data:break
                            child.stdin.write(data);child.stdin.flush()
                    except Exception:pass
                    finally:
                        try:child.stdin.close()
                        except Exception:pass
                feed=threading.Thread(target=upload,daemon=True);feed.start()
                while not stop.is_set():
                    data=child.stdout.read1(65536)
                    if not data:break
                    self.request.sendall(data)
            except Exception:pass
            finally:
                try:self.request.shutdown(socket.SHUT_RDWR)
                except OSError:pass
                if child:
                    if child.poll()is None:child.terminate()
                    try:child.wait(timeout=3)
                    except subprocess.TimeoutExpired:child.kill();child.wait(timeout=3)
                    with lock:live.pop(child.pid,None)
                    child.stdout.close()
                if feed:feed.join(timeout=2)
                self.server.slots.release()
    class Bridge(socketserver.ThreadingTCPServer):
        allow_reuse_address=False;daemon_threads=True;block_on_close=False;request_queue_size=32
        def __init__(self,port,row):
            self.port,self.row=port,row;self.slots=threading.BoundedSemaphore(24)
            super().__init__(("127.0.0.1",port),Handler)
        def handle_error(self,request,address):pass
    servers=[];started_servers=[]
    try:
        for port,row in selected.items():servers.append(Bridge(port,row))
        identity=process_identity(os.getpid())
        need(identity is not None,"BRIDGE_PROCESS_IDENTITY")
        backend._save(backend.sidecar/"bridge-state.json",{"binding_sha256":backend.runtime_sha,
            "process":identity,"ports":[3000,8000],"script_sha256":file_sha(Path(__file__)),
            "generations":{str(k):v for k,v in generation.items()}})
        for server in servers:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            started_servers.append(server)
        while not stop.wait(3):
            for port,row in selected.items():need(inspect(row)==generation[port],"BRIDGE_GENERATION")
    finally:
        stop.set()
        for server in servers:
            if server in started_servers:server.shutdown()
            server.server_close()
        with lock:children=list(live.values())
        for child in children:
            if child.poll()is None:child.terminate()
            try:child.wait(timeout=3)
            except subprocess.TimeoutExpired:child.kill();child.wait(timeout=3)


def file_sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "package", "plan", "owner", "owner-sha256", "binding", "binding-sha256", "cosign"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--approval-run", required=True, type=int)
    parser.add_argument("--bridge", action="store_true")
    args = parser.parse_args(argv)
    from hotfix_0045_windows_native import NativeBackend
    backend = NativeBackend(args.root, args.package, args.plan, args.owner, args.owner_sha256,
                            args.approval_run, args.cosign)
    backend.authorize()
    backend.load_start_binding(args.binding, args.binding_sha256)
    if args.bridge:
        backend.bridge_process = True
        backend.verify_active()
        serve_bound(backend)
        return
    from hotfix_0045_windows_execution import host_lock
    with host_lock(backend.root):
        try:
            backend.start_ordered()
            backend.verify_active()
            backend._spawn_bridge()
        except BaseException:
            if backend.startup_mutation_started:
                backend.emergency("STARTUP_FAILED")
            raise
    # This invocation never creates/replaces containers, changes a task or writes READY.


if __name__ == "__main__":
    main()
