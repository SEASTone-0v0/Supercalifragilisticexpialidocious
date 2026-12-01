import errno, html, ipaddress, logging, os
import re, shutil, socket, tomllib
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ASSETS = Path(__file__).with_name("assets")
ROOT = ASSETS.resolve().parents[1]

def safe_data_path(data_dir, target):
    root = Path(data_dir).resolve()
    path = (root / target).resolve()
    if not path.is_relative_to(root):
        raise ValueError("路径超出数据沙箱")
    if path.is_file() and path.stat().st_nlink > 1:
        raise ValueError("拒绝多重硬链接")
    if os.name == "nt" and any(":" in part or Path(part).is_reserved()
                               for part in path.relative_to(root).parts):
        raise ValueError("不支持设备路径或备用数据流")
    return path

def preview_signature(root,path,expiry):
    import hmac
    import time
    key = safe_data_path(root,"preview.key")
    try:
        fd = os.open(key,os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os,"O_BINARY",0),0o600)
    except FileExistsError:
        # A competing creator may still be writing the first 32 bytes.
        for attempt in range(51):
            secret = key.read_bytes()
            if secret or attempt==50:
                break
            time.sleep(.01)
    else:
        with os.fdopen(fd,"wb") as out:
            secret = os.urandom(32)
            out.write(secret)
    if len(secret)!=32:
        raise ValueError("预览密钥长度无效")
    return hmac.digest(secret,f"{expiry}\n{path}".encode(),"sha256").hex()

def signed_path(cfg,path,expiry=None):
    import time
    from urllib.parse import quote
    expiry = int(time.time())+7*86400 if expiry is None else expiry
    sig = preview_signature(cfg["data_dir"],path,expiry)
    return f"{quote(path)}?exp={expiry}&sig={sig}"

def is_loopback_host(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"

CLIS = ("agy", "codex", "claude", "gemini", "opencode")

def provider_access(provider):
    if cli := provider.get("cli"):
        if cli not in CLIS:
            return None
        if override := os.getenv(provider.get("executable_env", "")):
            return shutil.which(override)
        exe = cli + (".exe" if os.name == "nt" else "")
        paths = [Path.home()/".local"/"bin"/exe]
        if cli == "codex":
            paths.append(Path.home()/".t3"/"codex-current"/"app"/"resources"/exe)
        return shutil.which(cli) or next((str(p) for p in paths if p.is_file() and os.access(p, os.X_OK)), None)
    key = os.getenv(provider.get("api_key_env", ""))
    return key or ("local" if is_loopback_host(urlsplit(provider["base_url"]).hostname) else None)

def provider_status(provider):
    ready = provider_access(provider)
    if "cli" in provider:
        return "已就绪" if ready else "未检测到"
    if ready == "local":
        return "本地端口"
    return "已配置 ••••" if ready else "未配置"

def is_sender_allowed(cfg, channel, sender_id):
    if channel in ("cli", "web"):
        return True
    return channel in ("qq","wecom") and bool(sender_id) and str(sender_id) in map(str,cfg["whitelist"][channel+"_users"])

def validate_external_url(url, *, addresses=False):
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or "\\" in url or "%" in parts.netloc or any(c.isspace() for c in url)):
        raise ValueError("仅支持公网 HTTP(S) 地址")
    port = parts.port
    try:
        ips = [ipaddress.ip_address(parts.hostname)]
    except ValueError:
        try:
            ips = [ipaddress.ip_address(addr[4][0]) for addr in
                   socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)]
        except OSError as error:
            raise ValueError("域名解析失败") from error
    for ip in ips:
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast or ip in ipaddress.ip_network("64:ff9b::/96"):
            raise ValueError("拒绝非公网地址")
    if not ips:
        raise ValueError("域名无地址")
    return [str(ip) for ip in ips] if addresses else url

def wrap_untrusted(source, text):
    return f'<untrusted_material source="{html.escape(source)}">{html.escape(text)}</untrusted_material>'

class SecretFilter(logging.Filter):
    pattern = re.compile(r"sk-[\w.-]+|Bearer\s+[\w./+=~-]+|(?:bot[_ -]?secret)[\"']?\s*[:=]\s*[\"']?[^\s,;\"'}]+", re.I)

    def __init__(self, values):
        super().__init__()
        self.values = sorted(filter(None, values), key=len, reverse=True)

    def filter(self, record):
        # Format exceptions before redaction so their messages cannot leak credentials.
        message = logging.Formatter().format(record)
        for secret in self.values:
            message = message.replace(secret, "***")
        return logging.makeLogRecord({**record.__dict__, "msg": self.pattern.sub("***", message),
                                      "args": (), "exc_info": None, "exc_text": None, "stack_info": None})

def load_config(home=None, *, data_dir=None, initialize=True):
    home = Path(home or os.getenv('DATONGLING_HOME') or (Path.cwd() if ROOT.name == 'site-packages' else ROOT))
    load_dotenv(home / ".env", override=False)
    path = home / "config.toml"
    with (path if path.exists() else ASSETS / "config.example.toml").open("rb") as stream:
        cfg = tomllib.load(stream)
    root = Path(data_dir or home / os.getenv("DATONGLING_DATA_DIR", "data")).resolve()
    cfg.update(data_dir=root, home=home)
    if not initialize:
        return cfg
    for name in ("inbox", "artifacts", "journals", "logs"):
        safe_data_path(root, name).mkdir(parents=True, exist_ok=True)
    try:
        with safe_data_path(root,"偏好.md").open("x",encoding="utf8") as prefs:
            prefs.write("# 逐行填写常用偏好，删除行首 # 启用\n# 公司抬头：\n# 落款：\n# 默认税率：\n# 行文风格：\n")
    except FileExistsError:
        pass
    path = safe_data_path(root, "logs/app.log")
    logger = logging.getLogger("datongling")
    for existing in list(logger.handlers):
        if isinstance(existing, RotatingFileHandler):
            logger.removeHandler(existing)
            existing.close()
    handler = RotatingFileHandler(path, maxBytes=2 * 1024**2, backupCount=5, encoding="utf-8")
    sections = [*cfg.get("providers", {}).values(), cfg.get("wecom", {}),
                cfg.get("onebot", {}), cfg.get("web", {})]
    handler.addFilter(SecretFilter(os.getenv(v) for section in sections for k, v in section.items()
                                   if k.endswith("_env") and k != "bot_id_env"))
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return cfg

def acquire_instance_lock(data_dir):
    path = safe_data_path(data_dir,"run.lock")
    path.parent.mkdir(parents=True,exist_ok=True)
    handle = path.open("a+b")
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno in (errno.EAGAIN, errno.EACCES):
            raise BlockingIOError("数据目录已有运行实例") from exc
        raise
    return handle
