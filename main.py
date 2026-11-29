# Author: Hydrooxzgen
# Github: https://github.com/Hydrooxzgen
# This project uses the GPL-3.0 license, you can modify/distribute this project according to the GPL-3.0 license
# The EBC config format version is b0.3.6
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from uuid import uuid4

# ===== 常量定义区=====
# --- 路径常量 ---
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 挂载核心配置与系统文件安全防护卫士 (PEP 578: 严防第三方 Mod 篡改或删除核心配置)
try:
    from lib.security_guard import install_security_guard
    install_security_guard()
except Exception:
    pass

CONFIG_DIR = os.path.join(ROOT, "config")
CONFIG_PY = os.path.join(CONFIG_DIR, "config.py")
CONFIG_JSON = os.path.join(CONFIG_DIR, "config.json")
CONFIG_EXAMPLE_JSON = os.path.join(CONFIG_DIR, "config.example.json")
PERMISSION_JSON = os.path.join(CONFIG_DIR, "permission.json")
PERMISSION_EXAMPLE = os.path.join(CONFIG_DIR, "permission.example.json")
USERS_JSON = os.path.join(CONFIG_DIR, "users.json")
UPDATE_MARKER = os.path.join(ROOT, ".update_pending")

# --- 版本常量 ---
VERSION = "v1.1.3.1"
# ↓仅当不为None时从Github拉取更新日志, 反之则直接显示该变量内容。
DESCRIPTION = None
MINIMIUM_ALLOWED_VERSION = "v1.1.3.1" # 因为v1.1.3.1版本修复了安全漏洞，所以限制了降级
                                      # 但是如果你需要降级低于v1.1.0.1的版本，请更改这里的值为你想要降级到的版本号，如需完全删除限制，请改为0.0.0
                                      # 这可能是EnderBridge的最后一个含新功能的版本，以后可能只会不定期提供安全更新
                                      # 具体恢复时间未知

GITHUB_REPO = "Hydrooxzgen/EnderBridge"  # You can edit this to your own repository if you fork it :)

# --- 命令行开关常量 ---
IS_TESTING = "pytest" in sys.modules or any("pytest" in str(a).lower() for a in sys.argv)
WANT_RESET = ("--reset-all" in sys.argv) or ("--reset" in sys.argv)
WANT_EXPORT = "export" in sys.argv
WANT_EXPORT_CLEAR = WANT_EXPORT and "-clear" in sys.argv
WANT_LOAD_WITHOUT_CONFIG = "--load-without-config" in sys.argv
WANT_VIEW_VERSION = not IS_TESTING and ("--version" in sys.argv or "-v" in sys.argv)
WANT_SYSTEM_MODE = "--system" in sys.argv
WANT_SAFE_MODE = "--safe-mode" in sys.argv
WANT_HELP = not IS_TESTING and ("--help" in sys.argv or "-h" in sys.argv)
WANT_VIEW_DESCRIPTION = "--description" in sys.argv
WANT_GOTO_OOBE = "--goto-oobe" in sys.argv
WANT_UPDATE = "update" in sys.argv
WANT_ROLLBACK = "--rollback" in sys.argv
WANT_PREVIEW = "preview" in sys.argv
ARGV_NOT_EXIST = not IS_TESTING and not WANT_RESET\
and not WANT_VIEW_VERSION and not WANT_EXPORT \
and not WANT_VIEW_DESCRIPTION and not WANT_HELP \
and not WANT_ROLLBACK and not WANT_PREVIEW

# --- 终端提示符常量 ---
CONSOLE_PROMPT = "EnderBridge> "
RESTART_EXIT_CODE = 42
ENV_SUPERVISED = "_EB_SUPERVISED"


def _is_oneshot_command() -> bool:
    """判断当前命令行是否为单次执行即退出的工具指令(无需启动主控 Supervisor 守护)"""
    return bool(
        WANT_RESET
        or WANT_VIEW_VERSION
        or WANT_EXPORT
        or WANT_VIEW_DESCRIPTION
        or WANT_HELP
        or WANT_UPDATE
        or WANT_ROLLBACK
        or WANT_PREVIEW
        or ("--no-supervisor" in sys.argv)
        or (os.environ.get("EB_NO_SUPERVISOR") == "1")
    )

# ===== 自动迁移:将根目录下的旧配置文件安全移动到 config/ 目录 =====
os.makedirs(CONFIG_DIR, exist_ok=True)
import shutil as _shutil_migrate
for _fname in [
    "config.py", "config.py.bak", "config.json", "config.json.bak",
    "config.example.json",
    "permission.json", "permission.json.bak", "permission.example.json",
    "users.json", "users.example.json",
    "banlist.json",
]:
    _old = os.path.join(ROOT, _fname)
    _target = os.path.join(CONFIG_DIR, _fname)
    if os.path.exists(_old):
        # 若 config/ 目录下尚无该配置文件，优先安全迁移而非直接删除！
        if not os.path.exists(_target):
            try:
                _shutil_migrate.move(_old, _target)
            except Exception:
                pass
        else:
            try:
                os.remove(_old)
            except OSError:
                pass

def _parse_version(v: str) -> tuple:
    """解析版本号字符串(如 'b0.4.1 dev', 'b0.4.1')为可比较的元组 (0, 4, 1)"""
    v = v.strip().split()[0]  # 去掉 ' dev' 等后缀
    v = v.lstrip('bBvV')      # 去掉前缀 b/B/v/V
    parts = v.split('.')
    result = []
    for p in parts:
        try:
            result.append(int(p))
        except ValueError:
            break
    return tuple(result)


def _check_minimum_version(new_version: str) -> None:
    """检查新版本是否低于最低允许版本,是则中止升级"""
    if not new_version or not MINIMIUM_ALLOWED_VERSION:
        return
    try:
        new_ver = _parse_version(new_version)
        min_ver = _parse_version(MINIMIUM_ALLOWED_VERSION)
        if new_ver < min_ver:
            _update_err(
                f"目标版本 {new_version} 低于最低允许版本 {MINIMIUM_ALLOWED_VERSION},\n"
                f"操作终止"
            )
    except Exception:
        pass  # 版本格式异常时跳过检查,不阻塞升级


# ===== 依赖检测(必须早于任何第三方mod使用) ===== 
# 自动发现虚拟环境并检测核心依赖 (websockets, bcrypt)
def _ensure_venv_path() -> None:
    if IS_TESTING:
        return
    for _v in (".venv", "venv", "env"):
        _sp = os.path.join(ROOT, _v, "Lib", "site-packages")
        if not os.path.isdir(_sp):
            _lib = os.path.join(ROOT, _v, "lib")
            if os.path.isdir(_lib):
                for _pv in os.listdir(_lib):
                    _p = os.path.join(_lib, _pv, "site-packages")
                    if os.path.isdir(_p):
                        _sp = _p
                        break
        if os.path.isdir(_sp) and _sp not in sys.path:
            sys.path.insert(0, _sp)

_ensure_venv_path()

def _dependencies_ok() -> bool:
    try:
        import websockets  # noqa: F401
        import bcrypt      # noqa: F401
        return True
    except ImportError:
        return False


def _run_setup() -> None:
    print("========================================")
    print("  检测到缺少依赖, 正在安装依赖...")
    print("========================================")
    res = subprocess.run([sys.executable, "setup.py"], cwd=ROOT)
    if res.returncode != 0:
        print("依赖安装失败, 请手动运行 python setup.py 排查")
        sys.exit(1)
    # 安装成功后重启进程, 使新安装的包生效
    print("依赖安装完成, 重启进程...")
    os.execv(sys.executable, [sys.executable] + sys.argv)


if not WANT_RESET and not WANT_EXPORT and not _dependencies_ok():
    _run_setup()

# ===== 引导阶段(必须早于任何依赖 config.py 的模块加载) =====
# 依赖 config.json 的模块(lib/logger.py、lib/utils.py、lib/mods.py 等)均为延迟加载,
# 因此 config.json 缺失时(如 --reset-all 之后)可先在此根据模板自动补全,保证程序可启动。
# 此阶段判断启动参数并执行对应操作(ARGV_NOT_EXIST 见顶部常量区)
if not os.path.exists(CONFIG_PY) and not os.path.exists(CONFIG_JSON) and ARGV_NOT_EXIST:
    # 从模板初始化全新配置
    if os.path.exists(CONFIG_EXAMPLE_JSON):
        import shutil as _shutil_cfg
        _shutil_cfg.copy2(CONFIG_EXAMPLE_JSON, CONFIG_JSON)
        # 清理可能残留的旧备份, 保证重置彻底
        _bak = CONFIG_JSON + ".bak"
        if os.path.exists(_bak):
            try:
                os.remove(_bak)
            except OSError:
                pass
        # --load-without-config 跳过向导,必须清除 is_first_run,
        # 否则下次正常启动会误触发向导
        if WANT_LOAD_WITHOUT_CONFIG:
            try:
                with open(CONFIG_JSON, "r", encoding="utf-8") as _f:
                    _j = json.load(_f)
                if _j.get("is_first_run", False):
                    _j["is_first_run"] = False
                    with open(CONFIG_JSON, "w", encoding="utf-8") as _f:
                        json.dump(_j, _f, ensure_ascii=False, indent=2)
            except Exception:
                pass
        print("未找到 config.json, 已根据模板自动生成默认配置(可在向导中修改)")

# permission.json 缺失时从模板复制
if not os.path.exists(PERMISSION_JSON) and ARGV_NOT_EXIST:
    if os.path.exists(PERMISSION_EXAMPLE):
        with open(PERMISSION_EXAMPLE, "r", encoding="utf-8") as f:
            content = f.read()
        with open(PERMISSION_JSON, "w", encoding="utf-8") as f:
            f.write(content)
        _bak_perm = PERMISSION_JSON + ".bak"
        if os.path.exists(_bak_perm):
            try:
                os.remove(_bak_perm)
            except OSError:
                pass
        print("未找到 permission.json, 已根据模板自动生成默认权限配置")

# ===== 一键重置:python main.py --reset-all =====
# 清除所有配置文件(不启动服务器),并将模板 config.example.json 的 is_first_run 复位为 True
if WANT_RESET:
    files = ["config.py", "config.py.bak", "config.json", "config.json.bak", "permission.json", "permission.json.bak", "users.json", "banlist.json"]
    removed = []
    # 同时清理 config/ 子目录和根目录的旧配置文件,防止启动时自动迁移将旧文件恢复
    for name in files:
        for base in (CONFIG_DIR, ROOT):
            p = os.path.join(base, name)
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
                removed.append(name)
    try:
        import glob
        for f in glob.glob(os.path.join(CONFIG_DIR, "*.bak_reset_*")):
            try:
                os.remove(f)
            except OSError:
                pass
    except Exception:
        pass
    # 复位模板标记,下次启动自动进入向导重新配置
    try:
        if os.path.exists(CONFIG_EXAMPLE_JSON):
            with open(CONFIG_EXAMPLE_JSON, "r", encoding="utf-8") as f:
                tpl = json.load(f)
            if not tpl.get("is_first_run", False):
                tpl["is_first_run"] = True
                with open(CONFIG_EXAMPLE_JSON, "w", encoding="utf-8") as f:
                    json.dump(tpl, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    print("========================================")
    print("  配置已重置")
    print("========================================")
    sys.exit(0)

# 查看版本并退出
if WANT_VIEW_VERSION:
    print(f"EnderBridge {VERSION}")
    sys.exit(0)

# 显示描述并退出
if WANT_VIEW_DESCRIPTION:
    if DESCRIPTION is not None:
        print(DESCRIPTION)
    else:
        print(f"No description available. Please check the GitHub repository for more information.")
    sys.exit(0)

# 显示帮助并退出
if WANT_HELP:
    print(f"EnderBridge {VERSION}")
    print(f"{DESCRIPTION}")
    print()
    print("用法: python main.py [命令] [选项]")
    print()
    print("命令:")
    print("  (无参数)              正常启动服务器")
    print("  preview [蓝图文件]    离线本地 3D 预览蓝图(无需启动MC或客户端)")
    print("  update <压缩包>       一键升级(保留配置,默认自动备份)")
    print("  export [输出路径]     一键导出为zip")
    print("  --rollback [备份包]   回滚到指定备份(默认最新)")
    print()
    print("选项:")
    print("  --help, -h            显示此帮助信息")
    print("  --version, -v         显示当前版本")
    print("  --safe-mode           安全模式启动: 跳过第三方 Mod 加载，仅保留核心通信与 WebUI")
    print("  --reset-all           一键重置所有配置")
    print("  --load-without-config 跳过配置直接启动(调试用)")
    print("  --system              启用系统保留账户模式")
    print("  --goto-oobe           重新进入配置向导(保留当前配置)")
    print("  --bypass-backup       配合 update 命令使用,跳过更新前自动备份")
    print()
    print("示例:")
    print("  python main.py                                      启动服务器")
    print("  python main.py preview 樱花塔.litematic             在本地浏览器 3D 预览蓝图")
    print("  python main.py preview 樱花塔 --export out.html     导出独立离线 HTML 预览网页")
    print("  python main.py update update.zip                    从压缩包升级")
    print("  python main.py update update.zip --bypass-backup    跳过备份直接升级")
    print("  python main.py export                               导出为zip")
    print("  python main.py export D:/backup/eb.zip              导出到指定路径")
    print("  python main.py --reset-all                          重置所有配置")
    print("  python main.py --version                            查看版本")
    sys.exit(0)

# ===== 回滚:python main.py --rollback [备份包] =====
# 用更新前自动生成的备份覆盖当前项目(默认用最新备份),完成后退出不启动服务器。
# (WANT_ROLLBACK 开关常量见顶部)
if WANT_ROLLBACK:
    from version_manager.package import rollback, PackageError

    idx = sys.argv.index("--rollback")
    backup_arg = sys.argv[idx + 1] if len(sys.argv) > idx + 1 and not sys.argv[idx + 1].startswith("-") else None
    print("========================================")
    print("  正在回滚 EnderBridge ...")
    print(f"  当前版本: {VERSION}")
    if backup_arg:
        print(f"  指定备份: {backup_arg}")
    print("========================================")
    try:
        used = rollback(ROOT, backup_arg)
    except PackageError as e:
        print("========================================")
        print(f"  回滚失败: {e}")
        print("========================================")
        sys.exit(1)
    print("========================================")
    print(f"  回滚完成: {used}")
    print("  请重新启动: py -B main.py")
    print("========================================")
    sys.exit(0)

# ===== 一键升级:python main.py update <新版本压缩包> =====
# 从压缩包(zip / tar.gz)升级当前版本,保留 config.py / permission.json
# 等设置与 resources / structures / logs 等用户数据,完成后退出不启动服务器。
# 更新前自动备份到上级目录(保留最近 3 个),可用 --rollback 回滚。
# (WANT_UPDATE 开关常量见顶部)
if WANT_UPDATE:
    import shutil
    import tempfile

    from version_manager.package import (
        apply_archive,
        backup_dir,
        iter_archive_members,
        PackageError,
    )

    def _load_github_token() -> str:
        """从 config.py 读取 GitHub API Token"""
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("_cfg_token", CONFIG_PY)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return getattr(mod, "githubToken", "") or ""
            return ""
        except Exception:
            return ""

    def _github_headers() -> dict:
        """返回 GitHub API 请求头,附带 Token 认证（若有）"""
        headers = {"Accept": "application/vnd.github.v3+json"}
        token = _load_github_token()
        if token:
            headers["Authorization"] = f"token {token}"
        return headers

    def _update_err(msg):
        print("========================================")
        print(f"    失败: {msg}")
        print("  当前版本未做任何改动,可继续正常启动")
        print("========================================")
        sys.exit(1)

    # 兼容别名:旧内部函数名统一指向 version_manager.package
    def _update_archive_members(archive):
        """迭代压缩包成员,产出 (相对路径, 文件对象)"""
        try:
            yield from iter_archive_members(archive)
        except PackageError as e:
            _update_err(str(e))

    def _do_update(archive, new_version=None, auto_backup=True):
        if not os.path.isfile(archive):
            _update_err(f"找不到压缩包: {archive}")

        print("========================================")
        print(f"  正在升级 EnderBridge ...")
        print(f"  当前版本: {VERSION}")
        if new_version:
            print(f"  目标版本: {new_version}")
        print(f"  压缩包: {archive}")
        print("========================================")

        # 1. 先探测压缩包内容,校验为 EnderBridge 项目
        members = []
        try:
            for rel, _f in _update_archive_members(archive):
                members.append(rel)
        except Exception as e:
            _update_err(f"读取压缩包失败: {e}")
        if "main.py" not in members:
            _update_err("无法识别此更新包, 请确保你选择的是EnderBridge压缩包")

        # 1.5 版本降级检查:从压缩包中读取新版本号并与最低允许版本比较
        _check_minimum_version(new_version or "")
        # 如果 new_version 未提供,尝试从压缩包的 main.py 中提取
        if not new_version:
            try:
                for rel, fobj in _update_archive_members(archive):
                    if rel == "main.py" and fobj is not None:
                        _src = fobj.read().decode("utf-8", errors="replace")
                        _m = re.search(r'^VERSION\s*=\s*"([^"]+)"', _src, re.MULTILINE)
                        if _m:
                            _check_minimum_version(_m.group(1))
                        break
            except Exception:
                pass

        # 1.6 更新前自动备份(失败则中止,不动现有文件)
        if auto_backup:
            try:
                backup_path = backup_dir(ROOT)
            except PackageError as e:
                _update_err(str(e))
            print(f"  已备份当前版本: {backup_path}")
        else:
            print("  [提示] 已跳过更新前自动备份")

        # 2-4. 解压到临时目录(跳过数据区,模板放行) → 校验 → 覆盖到项目根目录
        try:
            copied = apply_archive(archive, ROOT)
        except PackageError as e:
            _update_err(str(e))
        else:
            print(f"  已覆盖 {copied} 个文件")

            # 5. 更新版本号
            if new_version:
                main_path = os.path.join(ROOT, "main.py")
                try:
                    with open(main_path, "r", encoding="utf-8") as f:
                        src = f.read()
                    new_src = re.sub(
                        r'^VERSION\s*=\s*"[^"]*"',
                        f'VERSION = "{new_version}"',
                        src,
                        count=1,
                        flags=re.MULTILINE,
                    )
                    if new_src != src:
                        with open(main_path, "w", encoding="utf-8") as f:
                            f.write(new_src)
                        print(f"  版本号已更新: {VERSION} → {new_version}")
                except Exception as e:
                    print(f"  警告: 版本号更新失败 ({e}),请手动修改 VERSION")

            # 6. 重新生成 requirements.txt 缺失依赖的自动安装由下次启动完成
            print("========================================")
            print("  升级完成!")
            print("  已保留: config/ 目录等设置与用户数据")
            print("  请重新启动: py -B main.py")
            print("========================================")
        sys.exit(0)

    def _download_release(tag=None):
        """从 GitHub Releases 下载压缩包,返回本地临时文件路径

        Args:
            tag: 版本标签(如 "b0.1.0"),None 表示最新版本
        """
        import urllib.parse
        import urllib.request
        import urllib.error

        if tag:
            api_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/tags/{urllib.parse.quote(tag)}"
        else:
            # releases/latest 只返回正式版;仓库最新版本为预览版(prerelease)时会返回 404,
            # 改用列表接口取最新一条(含预览版),与 WebUI 检查更新保持一致。
            api_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=1"

        print(f"  正在查询 GitHub Releases ...")
        print(f"  API: {api_url}")

        # 1. 查询 release 信息
        data: dict = {}
        try:
            req = urllib.request.Request(api_url, headers=_github_headers())
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list):
                # 列表接口返回数组,取最新一条
                if not data:
                    _update_err(f"GitHub 上未找到版本 latest\n  仓库: {GITHUB_REPO}")
                data = data[0]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                ver = tag or "latest"
                _update_err(f"GitHub 上未找到版本 {ver}\n  仓库: {GITHUB_REPO}")
            _update_err(f"查询 GitHub Releases 失败: {e}")
        except Exception as e:
            _update_err(f"网络请求失败: {e}")

        if not isinstance(data, dict):
            _update_err("GitHub API 返回格式异常")

        release_tag = data.get("tag_name", "unknown")
        release_name = data.get("name") or release_tag
        print(f"  版本: {release_name} ({release_tag})")

        # 2. 查找 zip 或 tar.gz 资源
        assets = data.get("assets", [])
        asset = None
        for a in assets:
            name = a.get("name", "").lower()
            if name.endswith(".zip") or name.endswith((".tar.gz", ".tgz")):
                asset = a
                break

        if not asset:
            _update_err(f"版本 {release_tag} 中未找到 zip/tar.gz 压缩包资源")
        assert asset is not None

        download_url = asset["browser_download_url"]
        asset_name = asset["name"]
        print(f"  资源: {asset_name}")
        print(f"  下载: {download_url}")

        # 3. 下载到临时文件
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=os.path.splitext(asset_name)[1], prefix="enderbridge_dl_")
        try:
            print(f"  正在下载 ...")
            req = urllib.request.Request(download_url, headers=_github_headers())
            with urllib.request.urlopen(req, timeout=120) as resp:
                total = int(resp.headers.get("Content-Length", 0))
                downloaded = 0
                with os.fdopen(tmp_fd, "wb") as f:
                    tmp_fd = -1  # fdopen 会接管关闭
                    while True:
                        chunk = resp.read(8192)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total:
                            pct = downloaded * 100 // total
                            sys.stdout.write(f"\r  下载进度: {pct}% ({downloaded}/{total})")
                            sys.stdout.flush()
                if total:
                    print()  # 换行
            print(f"  下载完成: {tmp_path}")
            return tmp_path
        except Exception as e:
            if tmp_fd >= 0:
                os.close(tmp_fd)
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
            _update_err(f"下载失败: {e}")

    def _download_commit(ref=None):
        """从 GitHub 下载指定 commit 的源码压缩包

        Args:
            ref: commit SHA 或分支名(如 "abc1234","HEAD","main"),None 表示默认分支最新
        Returns:
            (本地临时文件路径, 版本号字符串)
        """
        import urllib.parse
        import urllib.request
        import urllib.error

        ref = ref or "HEAD"

        # 1. 解析 ref → 获取 commit 信息
        if ref.upper() == "HEAD" or ref == "":
            # 获取默认分支最新 commit
            api_url = f"https://api.github.com/repos/{GITHUB_REPO}/commits/HEAD"
        else:
            api_url = f"https://api.github.com/repos/{GITHUB_REPO}/commits/{urllib.parse.quote(ref)}"

        print(f"  正在查询 GitHub Commits ...")
        print(f"  API: {api_url}")

        commit_data = None
        try:
            req = urllib.request.Request(api_url, headers=_github_headers())
            with urllib.request.urlopen(req, timeout=30) as resp:
                commit_data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                _update_err(f"GitHub 上未找到 commit: {ref}\n  仓库: {GITHUB_REPO}")
            _update_err(f"查询 GitHub Commits 失败: {e}")
        except Exception as e:
            _update_err(f"网络请求失败: {e}")

        if not isinstance(commit_data, dict):
            _update_err("GitHub API 返回格式异常")
        assert isinstance(commit_data, dict)

        sha = commit_data["sha"]
        short_sha = sha[:7]
        commit_msg = commit_data.get("commit", {}).get("message", "").split("\n")[0]
        print(f"  Commit: {short_sha} - {commit_msg}")

        # 2. 检查此 commit 是否有 tag
        version = None
        try:
            tags_url = f"https://api.github.com/repos/{GITHUB_REPO}/tags"
            req = urllib.request.Request(tags_url, headers=_github_headers())
            with urllib.request.urlopen(req, timeout=30) as resp:
                tags = json.loads(resp.read().decode("utf-8"))
            for tag in tags:
                tag_sha = tag.get("commit", {}).get("sha", "")
                if tag_sha == sha:
                    version = tag["name"]
                    print(f"  已关联 Tag: {version}")
                    break
        except Exception:
            pass

        if not version:
            version = short_sha
            print(f"  无关联 Tag,使用 Commit ID: {version}")

        # 3. 下载源码压缩包(zipball)
        download_url = f"https://api.github.com/repos/{GITHUB_REPO}/zipball/{sha}"
        print(f"  下载: {download_url}")

        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".zip", prefix="enderbridge_commit_")
        try:
            print(f"  正在下载 ...")
            req = urllib.request.Request(download_url, headers=_github_headers())
            with urllib.request.urlopen(req, timeout=120) as resp:
                total = int(resp.headers.get("Content-Length", 0))
                downloaded = 0
                with os.fdopen(tmp_fd, "wb") as f:
                    tmp_fd = -1
                    while True:
                        chunk = resp.read(8192)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total:
                            pct = downloaded * 100 // total
                            sys.stdout.write(f"\r  下载进度: {pct}% ({downloaded}/{total})")
                            sys.stdout.flush()
                if total:
                    print()
            print(f"  下载完成: {tmp_path}")
            return tmp_path, version
        except Exception as e:
            if tmp_fd >= 0:
                os.close(tmp_fd)
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
            _update_err(f"下载失败: {e}")

    # update 命令解析
    bypass_backup = "--bypass-backup" in sys.argv
    cfg_auto_backup = True
    try:
        if os.path.exists(CONFIG_JSON):
            with open(CONFIG_JSON, "r", encoding="utf-8") as f:
                _c = json.load(f)
                cfg_auto_backup = bool((_c.get("updateConfig") or {}).get("autoBackup", True))
    except Exception:
        pass

    should_backup = (not bypass_backup) and cfg_auto_backup

    upd_pos = sys.argv.index("update")
    pos_args = [a for a in sys.argv[upd_pos + 1:] if not a.startswith("--")]

    if "--local" in sys.argv:
        # 本地更新:py main.py update --local <压缩包> [--bypass-backup]
        idx = sys.argv.index("--local")
        local_args = [a for a in sys.argv[idx + 1:] if not a.startswith("--")]
        if local_args:
            _do_update(local_args[0], auto_backup=should_backup)
        else:
            _update_err("用法: python main.py update --local <新版本压缩包路径> [--bypass-backup]")
    elif "--online" in sys.argv:
        idx = sys.argv.index("--online")
        rest = [a for a in sys.argv[idx + 1:] if not a.startswith("--")]

        if rest and rest[0].lower() == "commit":
            # commit 模式:py main.py update --online commit [HEAD|commitID] [--bypass-backup]
            ref = rest[1] if len(rest) > 1 else None
            dl_path, new_ver = _download_commit(ref)  # type: ignore[misc]
            try:
                _do_update(dl_path, new_version=new_ver, auto_backup=should_backup)
            finally:
                try:
                    if dl_path:
                        os.unlink(dl_path)
                except Exception:
                    pass
        else:
            # release 模式:py main.py update --online [release] [版本号] [--bypass-backup]
            tag = None
            if rest:
                if rest[0].lower() == "release":
                    if len(rest) > 1:
                        tag = rest[1]
                else:
                    tag = rest[0]
            dl_path = _download_release(tag)
            try:
                _do_update(dl_path, new_version=tag, auto_backup=should_backup)
            finally:
                try:
                    if dl_path:
                        os.unlink(dl_path)
                except Exception:
                    pass
    elif pos_args:
        # 无标志但有参数:py main.py update <压缩包> [--bypass-backup] → 当作 --local
        _do_update(pos_args[0], auto_backup=should_backup)
    else:
        # 无参数:默认从 GitHub 下载最新 release
        dl_path = _download_release()
        try:
            _do_update(dl_path, auto_backup=should_backup)
        finally:
            try:
                if dl_path:
                    os.unlink(dl_path)
            except Exception:
                pass

# ===== 离线本地蓝图 3D 预览: python main.py preview <蓝图文件/路径> =====
# 无需启动 Minecraft 服务器或连接客户端，秒级在本地浏览器呈现三维体素投影
if WANT_PREVIEW:
    import argparse
    from lib.studio import preview_blueprint_locally

    idx = sys.argv.index("preview")
    sub_args = sys.argv[idx + 1:]

    parser = argparse.ArgumentParser(prog="python main.py preview", description="EnderBridge 离线 3D 蓝图本地预览")
    parser.add_argument("file", nargs="?", default="", help="蓝图文件名 (如 樱花塔.litematic) 或完整物理路径")
    parser.add_argument("--export", "-o", default=None, help="导出独立的单文件离线 HTML 路径 (不指定则默认保存在 logs/ 并自动唤起浏览器)")
    parser.add_argument("--no-browser", action="store_true", help="仅生成本地 HTML 预览文件，不自动唤起默认浏览器")

    parsed = parser.parse_args(sub_args)
    target_file = parsed.file.strip()

    try:
        out_path = preview_blueprint_locally(
            target=target_file,
            export_path=parsed.export,
            open_browser=not parsed.no_browser
        )
        print("========================================")
        print("  EnderBridge 蓝图离线 3D 本地预览")
        print("========================================")
        print(f"  已成功生成本地 3D 预览文件:")
        print(f"  {out_path}")
        if not parsed.no_browser:
            print("  已在默认浏览器打开 3D 视轨交互界面")
        print("========================================")
        sys.exit(0)
    except Exception as e:
        print("========================================")
        print(f"  本地预览失败: {e}")
        print("========================================")
        sys.exit(1)

# ===== WebUI 触发的更新:检测 .update_pending 标记文件(路径常量见顶部) =====
if os.path.isfile(UPDATE_MARKER) and not WANT_UPDATE:
    # WebUI 写入了待更新的压缩包路径,立即执行更新
    try:
        with open(UPDATE_MARKER, "r", encoding="utf-8") as f:
            pending_path = f.read().strip()
    except Exception:
        pending_path = ""
    finally:
        try:
            os.remove(UPDATE_MARKER)
        except Exception:
            pass
    if pending_path and os.path.isfile(pending_path):
        from version_manager.package import apply_archive, backup_dir, PackageError, get_archive_version

        # 检查是否低于最低允许版本, 防止降级到危险版本
        pending_ver = get_archive_version(pending_path)
        if pending_ver and MINIMIUM_ALLOWED_VERSION:
            try:
                if _parse_version(pending_ver) < _parse_version(MINIMIUM_ALLOWED_VERSION):
                    print("========================================")
                    print(f"  [安全拦截] 目标版本 {pending_ver} 低于最低允许版本 {MINIMIUM_ALLOWED_VERSION}")
                    print("  更新操作已终止，当前版本未受影响")
                    print("========================================")
                    pending_path = None
            except Exception:
                pass

    if pending_path and os.path.isfile(pending_path):
        print("========================================")
        print(f"  WebUI 触发更新: {pending_path}")
        print(f"  当前版本: {VERSION}")
        if pending_ver:
            print(f"  目标版本: {pending_ver}")
        print("========================================")

        try:
            try:
                # 检查配置判断是否自动备份
                do_backup = True
                try:
                    if os.path.exists(CONFIG_JSON):
                        with open(CONFIG_JSON, "r", encoding="utf-8") as f:
                            _cfg = json.load(f)
                            do_backup = bool((_cfg.get("updateConfig") or {}).get("autoBackup", True))
                except Exception:
                    pass

                if do_backup:
                    backup_path = backup_dir(ROOT)
                    print(f"  已备份当前版本: {backup_path}")
                else:
                    print("  [提示] 根据配置已跳过更新前自动备份 (updateConfig.autoBackup = false)")

                copied = apply_archive(pending_path, ROOT)
            except PackageError as e:
                print(f"  更新失败: {e}")
                sys.exit(1)
            print(f"  已覆盖 {copied} 个文件")
            print("  文件已覆盖,正在重启以加载新版本...")
            # 覆盖完成后磁盘上已是新版本代码,但内存中仍是旧代码
            # 需要再启动一次新进程,让新代码正确加载并显示版本号
            # (.update_pending 已在上方删除,新进程不会重复执行更新)
            # 等待端口释放:旧进程的 destroy() 已关闭服务器,但 Windows 上
            # TCP 端口可能仍在 TIME_WAIT 状态,需等待 OS 回收后新进程才能绑端口
            print("  等待端口释放...")
            if os.environ.get(ENV_SUPERVISED) == "1":
                os._exit(RESTART_EXIT_CODE)
            else:
                try:
                    import subprocess
                    subprocess.Popen([sys.executable] + sys.argv, cwd=ROOT)
                except Exception as e:
                    print(f"  重启失败: {e},请手动重启服务器")
                os._exit(0)
        except Exception as e:
            print(f"  更新失败: {e}")
else:
    tmp = ""

# ===== WebUI 触发的回滚:检测 .rollback_pending 标记文件 =====
ROLLBACK_MARKER = os.path.join(ROOT, ".rollback_pending")
if os.path.isfile(ROLLBACK_MARKER) and not WANT_ROLLBACK:
    try:
        with open(ROLLBACK_MARKER, "r", encoding="utf-8") as f:
            rollback_path = f.read().strip()
    except Exception:
        rollback_path = ""
    finally:
        try:
            os.remove(ROLLBACK_MARKER)
        except Exception:
            pass
    if rollback_path and os.path.isfile(rollback_path):
        from version_manager.package import rollback as do_rollback, PackageError

        print("========================================")
        print(f"  WebUI 触发回滚: {rollback_path}")
        print(f"  当前版本: {VERSION}")
        print("========================================")
        try:
            used = do_rollback(ROOT, rollback_path)
            print(f"  已回滚到: {used}")
            print("  正在重启以加载回滚后的版本...")
            print("  等待端口释放...")
            if os.environ.get(ENV_SUPERVISED) == "1":
                os._exit(RESTART_EXIT_CODE)
            else:
                try:
                    import subprocess
                    subprocess.Popen([sys.executable] + sys.argv, cwd=ROOT)
                except Exception as e:
                    print(f"  重启失败: {e},请手动重启服务器")
                os._exit(0)
        except PackageError as e:
            print(f"  回滚失败: {e}")


# 将项目代码打包为 zip(排除用户数据/设置,与 update 命令的保留规则对称),
# 生成的压缩包可直接用于:python main.py update <压缩包> 升级其他实例。
if WANT_EXPORT:
    from datetime import datetime

    from version_manager.package import collect_export_files, create_export_zip, PackageError

    def _export_err(msg):
        print("======================================")
        print(f"  导出失败: {msg}")
        print("======================================")
        sys.exit(1)

    # 输出路径:默认当前工作目录 EnderBridge_export_<时间戳>.zip
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    default_name = f"EnderBridge_export_{stamp}.zip"
    if len(sys.argv) > sys.argv.index("export") + 1:
        out = os.path.abspath(sys.argv[sys.argv.index("export") + 1])
        # 若路径是目录或不以 .zip 结尾,自动在其下生成默认文件名
        if os.path.isdir(out) or not out.lower().endswith(".zip"):
            out = os.path.join(out, default_name)
    else:
        out = os.path.abspath(os.path.join(os.getcwd(), default_name))

    # 输出文件不能位于项目目录内,否则会把自己打进压缩包
    if out == ROOT or out.startswith(ROOT + os.sep):
        _export_err("输出路径不能位于项目目录内,请放到上级目录或指定其他位置")

    export_ignore_path = os.path.join(ROOT, ".exportignore")
    ignore_spec = None
    if os.path.isfile(export_ignore_path):
        from version_manager.package import ExportIgnore
        ignore_spec = ExportIgnore.from_file(export_ignore_path)

    try:
        files = collect_export_files(ROOT, export_ignore=ignore_spec)
    except PackageError as e:
        _export_err(str(e))

    print("======================================")
    print(f"  正在导出 EnderBridge ...")
    if ignore_spec and ignore_spec.rules:
        # print(f"  已加载忽略规则: .exportignore ({len(ignore_spec.rules)} 条规则)")
        pass
    print(f"  文件数量: {len(files)}")
    print(f"  输出路径: {out}")
    print("======================================")

    try:
        create_export_zip(ROOT, out, export_ignore=ignore_spec)
    except PackageError as e:
        _export_err(str(e))

    size_kb = os.path.getsize(out) / 1024.0
    print("======================================")
    print(f"  导出完成: {out} ({size_kb:.1f} KB)")
    print(f"  使用方法: python main.py update {out}")
    print("======================================")
    # export -clear:导出后自动执行 reset-all
    if WANT_EXPORT_CLEAR:
        print("  正在执行 --reset-all ...")
        for name in ["config.py", "config.py.bak", "config.json", "config.json.bak", "permission.json", "permission.json.bak", "users.json", "banlist.json"]:
            p = os.path.join(CONFIG_DIR, name)
            if os.path.exists(p):
                os.remove(p)
        # 复位 JSON 模板标记
        try:
            if os.path.exists(CONFIG_EXAMPLE_JSON):
                with open(CONFIG_EXAMPLE_JSON, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("is_first_run", False):
                    data["is_first_run"] = True
                    with open(CONFIG_EXAMPLE_JSON, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        print("  配置已重置")
    sys.exit(0)

# 确保项目根目录可导入
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# ===== 资源目录自愈:确保默认资源目录存在 =====
# basePath(music/mcfunc/ezmatic/image)与 ezmatic 导出目录 structures
# 缺失时自动创建,避免首次运行找不到目录(如投影目录 resources/ezmatic)。
try:
    from lib.config_loader import get_config as _get_cfg
    _cfg = _get_cfg()
    _cfg_format = _cfg.get("_config_format", "json")
except Exception:
    _cfg = {}
    _cfg_format = "py"



# 兼容路径适配函数:JSON 格式下 basePath/resolvePath 不存在,直接使用相对路径
try:
    from config import basePath, resolvePath
    _resource_dirs = [resolvePath(d) for d in list(basePath.values())]
except Exception:
    resolvePath = None
    _resource_dirs = [
        "./resources/midi",
        "./resources/mcfunc",
        "./resources/ezmatic",
        "./resources/pictures",
    ]
if resolvePath is not None:
    _resource_dirs.append(resolvePath("./structures"))  # ezmatic 导出目录
for _d in _resource_dirs:
    try:
        os.makedirs(_d, exist_ok=True)
    except OSError:
        pass

# ===== 动态加载依赖 config 的本地模块 =====
from lib import shared
from lib.logger import close_log_streams
from lib.utils import ClientConnection, Utils
from lib.current import Current
from lib.mods import ClientModManager, ServerModManager

# 从 config_loader 获取 wsConfig(JSON 优先,Python 回退)
wsConfig = _cfg.get("wsConfig", {})
if not wsConfig:
    try:
        from config import wsConfig as _py_wsConfig
        wsConfig = _py_wsConfig
    except Exception:
        wsConfig = {}

# 安全网:如果 ARGV_NOT_EXIST 阶段因某种原因未创建 config.json,此处兜底
if not os.path.exists(CONFIG_JSON) and not os.path.exists(CONFIG_PY) and ARGV_NOT_EXIST:
    if os.path.exists(CONFIG_EXAMPLE_JSON):
        import shutil as _shutil_cfg2
        _shutil_cfg2.copy2(CONFIG_EXAMPLE_JSON, CONFIG_JSON)
        print("未找到 config.json, 已根据模板自动生成默认配置(安全网)")

# is_first_run 检测:JSON 优先
is_first_run = _cfg.get("is_first_run", None)
if is_first_run is None:
    if os.path.exists(CONFIG_JSON):
        try:
            with open(CONFIG_JSON, "r", encoding="utf-8") as f:
                _j = json.load(f)
            is_first_run = _j.get("is_first_run", False)
        except Exception:
            is_first_run = False
    elif os.path.exists(CONFIG_EXAMPLE_JSON):
        # config.json 不存在或读取失败,从 config.example.json 兜底
        try:
            with open(CONFIG_EXAMPLE_JSON, "r", encoding="utf-8") as f:
                _j = json.load(f)
            is_first_run = _j.get("is_first_run", False)
        except Exception:
            is_first_run = False
    else:
        is_first_run = False

# --migrate-config: 将 config.py 迁移到 config.json
if "--migrate-config" in sys.argv:
    from lib.config_loader import migrate_py_to_json
    if migrate_py_to_json():
        print("迁移完成, 请重启服务器")
    else:
        print("迁移失败: 未找到 config.py 或迁移出错")
    sys.exit(0)

# --downgrade-config: 将 config.json 降级为 config.py
if "--downgrade-config" in sys.argv:
    from lib.config_loader import migrate_json_to_py
    if migrate_json_to_py():
        print("降级完成, 请重启服务器")
    else:
        print("降级失败: 未找到 config.json 或降级出错")
    sys.exit(0)


# ===== WebSocket 服务器 =====
import websockets
from websockets.protocol import State

# 当前所有连接(含未初始化完成的),用于关闭时统一通知
connections = set()
# 已发送过连接通知的客户端 IP（避免 MCBE 握手重连时重复发送）
_notified_ips = set()
server = None
# 主事件循环引用(供 Web 管理界面线程提交关闭协程,实现一键重启)
_main_loop = None
# 阻塞 Future 引用(供 Ctrl+C / exit 触发优雅关闭)
_main_future = None


async def connection_handler(ws):
    """处理客户端连接"""
    global connections
    # 获取客户端 IP
    client_ip = ws.remote_address[0] if ws.remote_address else "unknown"

    # 封禁检查:拒绝已封禁 IP 的连接
    from lib import banlist
    if banlist.is_banned(client_ip):
        shared.logger.warning(f"封禁连接被拒绝: {client_ip}")
        try:
            await ws.close(1008, "你的 IP 已被封禁")
        except Exception:
            pass
        return

    shared.logger.info(f"客户端 {client_ip} 已连接")
    from lib.logger import audit_log
    audit_log.append("connect", client_ip, "客户端已连接")

    # 分配唯一 ID,用于客户端 Mod 存储和事件总线隔离
    conn = ClientConnection(ws)
    conn.id = str(uuid4())  # type: ignore[attr-defined]
    connections.add(conn)

    try:
        from lib.webhook import webhook
        webhook.dispatch(
            "client_connection",
            "info",
            "Minecraft 客户端已连接",
            f"客户端从 `{client_ip}` 成功接入 WebSocket 服务 (当前总连接数: {len(connections)})",
            {"ip": client_ip, "total_connections": len(connections)},
        )
    except Exception:
        pass

    client_mod = None
    initialized = False

    # 消息接收循环(初始化完成前忽略客户端消息,与 JS 一致)
    async def message_loop():
        nonlocal client_mod, initialized
        async for message in ws:
            try:
                from lib.sys_metrics import metrics_collector
                metrics_collector.record_message()
            except Exception:
                pass
            if not initialized or conn.utils is None:
                continue
            # 仅 JSON 解析需捕获,非 JSON 消息直接忽略
            try:
                text = message.decode("utf-8") if isinstance(message, bytes) else str(message)
                data = json.loads(text)
            except Exception:
                continue
            # 将消息解析为 JSON 后分发给工具类处理
            conn.utils.onMessage(data)
            # 通知客户端 Mod 收到消息
            if client_mod:
                client_mod.call_mod_method("onPocket", data)
            # 通知服务端 Mod 收到消息
            ServerModManager.on_message(conn, data)

    msg_task = asyncio.get_running_loop().create_task(message_loop())

    # 延迟初始化:MCBE 客户端建立 WebSocket 连接后需约 1 秒完成内部握手,
    # 若立即发送命令(权限检测 /list、SAPI 检测 /gmsg、订阅、欢迎消息等),
    # 客户端会主动断开并重连(表现为"每次启动都要断开一次才能连上")。
    try:
        await asyncio.sleep(1.0)
    except asyncio.CancelledError:
        msg_task.cancel()
        connections.discard(conn)
        return

    # 延迟期间客户端可能已断开,检查连接状态
    if ws.state != State.OPEN:
        msg_task.cancel()
        connections.discard(conn)
        return

    # 为当前客户端绑定工具方法(runCommand, subscribe, tell 等)
    conn.utils = Utils(conn)  # type: ignore[attr-defined]

    # 记录第一个连接的客户端为主客户端
    is_main_client = Current.client is None
    if is_main_client:
        Current.client = conn  # type: ignore[assignment]
        shared.logger.info("主客户端已连接")

    # 实例化客户端 Mod,注入当前连接
    client_mod = ClientModManager(conn)
    conn.clientMod = client_mod  # type: ignore[attr-defined]
    Current.client_mods[conn] = client_mod

    # 通知服务端 Mod 客户端已连接
    ServerModManager.on_client_connect(conn, is_main_client)

    # 广播连接通知（用 /me 避免 tellraw 重复显示）
    if client_ip not in _notified_ips:
        _notified_ips.add(client_ip)
        conn._fire_send_command(f"me §e{wsConfig.get('name', 'starws')} | §fSystem > §i已连接")
    initialized = True

    # 等待消息循环结束(连接关闭)
    try:
        await msg_task
    except asyncio.CancelledError:
        pass
    except websockets.exceptions.WebSocketException:
        # 客户端断开(含 MCBE 非标准关闭导致的无 close frame 协议错误 1002),
        # 属正常连接结束,无需记录为错误
        pass
    except Exception as e:
        shared.logger.error(f"消息循环异常: {e}")

    # ===== 客户端断开连接 =====
    connections.discard(conn)
    _notified_ips.discard(client_ip)
    shared.logger.info(f"客户端 {client_ip} 连接已关闭")
    from lib.logger import audit_log
    audit_log.append("disconnect", client_ip, "客户端已断开")

    try:
        from lib.webhook import webhook
        webhook.dispatch(
            "client_connection",
            "warning",
            "Minecraft 客户端已断开",
            f"客户端 `{client_ip}` 连接已断开 (剩余连接数: {len(connections)})",
            {"ip": client_ip, "remaining_connections": len(connections)},
        )
    except Exception:
        pass

    # 通知服务端 Mod 客户端已断开连接
    ServerModManager.on_client_disconnect(conn, conn is Current.client)

    # 若为主客户端断开,重置主客户端状态
    if conn is Current.client:
        Current.reset()
        shared.logger.info("主客户端连接已关闭")

    # 销毁该客户端的所有 Mod 实例
    Current.client_mods.pop(conn, None)
    if client_mod:
        client_mod.destroy()

    # 清理工具类回调映射,防止内存泄漏
    if conn.utils is not None:
        conn.utils.destroy()


# ===== 主入口 =====
# 启动时刻(供 Web 仪表盘展示运行时间)
_start_time = time.time()

# 玩家名缓存: IP -> 玩家名
_player_names: dict[str, str] = {}


def _parse_list_output(text: str) -> list[str]:
    """解析 /list 命令输出, 提取玩家名列表

    典型输出: "There are 2 of a max of 20 players online: Player1, Player2"
    或中文: "目前有 1/8 个玩家在线：\nENTROCRAFT"
    """
    if not text:
        return []
    import re
    # 英文格式: "players online: name1, name2"
    m = re.search(r"players? online:\s*(.+)$", text, re.IGNORECASE)
    if not m:
        # 中文格式: "玩家在线：" 或 "玩家在线:" 后面可能跟换行
        m = re.search(r"玩家在线[：:]\s*(.+)$", text, re.MULTILINE)
    if not m:
        return []
    names_str = m.group(1).strip()
    if not names_str:
        return []
    # 分割：支持逗号、中文逗号、换行
    names = re.split(r"[,, \n]+", names_str)
    return [n.strip() for n in names if n.strip()]


async def _player_list_polling_task() -> None:
    """后台任务：定期执行 /list 获取玩家名"""
    global _player_names
    shared.logger.info("玩家列表轮询任务已启动")
    while True:
        try:
            # 读取配置
            from lib.config_loader import get_config
            config = get_config()
            polling = config.get("playerListPolling", {})
            if not polling.get("enabled", False):
                await asyncio.sleep(10)
                continue
            interval = polling.get("intervalSeconds", 30)
            if interval < 5:
                interval = 5

            # 只有主客户端连接时才轮询
            client = Current.client
            if client and client.is_open:
                try:
                    data = await client.runCommand("/list")
                    body = data.get("body", {}) if isinstance(data, dict) else {}
                    status_msg = body.get("statusMessage", "")
                    names = _parse_list_output(status_msg)
                    if names:
                        # 简单映射：假设主客户端 IP 对应第一个玩家名
                        # 实际场景下可能需要更复杂的映射逻辑
                        ip = "unknown"
                        try:
                            ip = client.ws.remote_address[0] if client.ws.remote_address else "unknown"
                        except Exception:
                            pass
                        if ip != "unknown":
                            _player_names[ip] = names[0]  # 取第一个作为主客户端名
                        # 如果有多个连接, 可以尝试按顺序映射
                        for i, conn in enumerate(connections):
                            if i < len(names):
                                try:
                                    cip = conn.ws.remote_address[0] if conn.ws.remote_address else "unknown"
                                except Exception:
                                    cip = "unknown"
                                if cip != "unknown":
                                    _player_names[cip] = names[i]
                except Exception as e:
                    shared.logger.debug(f"玩家列表轮询失败: {e}")

            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            break
        except Exception as e:
            shared.logger.debug(f"玩家列表轮询任务异常: {e}")
            await asyncio.sleep(10)


def _webui_status() -> dict:
    """为 Web 仪表盘提供实时状态"""
    # 收集在线玩家详情
    players = []
    for conn in connections:
        ip = "unknown"
        try:
            ip = conn.ws.remote_address[0] if conn.ws.remote_address else "unknown"
        except Exception:
            pass
        role = "主客户端" if conn is Current.client else "副客户端"
        connected_at = getattr(conn, "connect_time", 0)
        player_name = _player_names.get(ip, "")
        players.append({
            "ip": ip,
            "name": player_name,
            "role": role,
            "connectedAt": connected_at,
            "isMain": conn is Current.client,
        })
    return {
        "clients": len(connections),
        "uptime": int(time.time() - _start_time),
        "players": players,
    }


def _start_webui() -> None:
    """启动 Web 管理界面(每次启动都监听配置的 Web 端口)"""
    try:
        from webui.server import set_app_info, set_console_handler, set_event_loop, set_restart_handler, set_status_provider, set_system_mode, start_webui
        try:
            from webui.server import set_safe_mode
            set_safe_mode(WANT_SAFE_MODE)
        except ImportError:
            pass
        # 加载用户系统(首次运行/升级时自动创建 admin + guest)
        from lib.users import user_manager
        user_manager.load()
        # 加载 IP 封禁列表
        from lib import banlist
        banlist.load()
        # 从配置加载自动封禁参数(window/threshold/duration)和开关
        banlist.load_auto_ban_config()
        # 首次运行或升级:打印 admin 凭证到终端并输出到日志
        if user_manager._first_run_password:
            admin_pw = user_manager._first_run_password
            user_manager._first_run_password = None
            print("=" * 44, flush=True)
            print("  [EnderBridge] WebUI 用户系统已初始化", flush=True)
            print(f"  用户名: admin", flush=True)
            print(f"  密  码: {admin_pw}", flush=True)
            print(f"  访客:   guest (无需密码)", flush=True)
            print("  请牢记密码,可在 WebUI 用户管理中修改。", flush=True)
            print("=" * 44, flush=True)
        set_status_provider(_webui_status)
        set_restart_handler(_request_restart)
        set_event_loop(asyncio.get_running_loop())
        set_console_handler(_dispatch_console_command)
        set_app_info(GITHUB_REPO, VERSION, DESCRIPTION, minimum_version=MINIMIUM_ALLOWED_VERSION)
        set_system_mode(WANT_SYSTEM_MODE)
        start_webui()
    except Exception as error:
        shared.logger.warning(f"Web 管理界面启动失败: {error}")


def _request_restart() -> None:
    """由 Web 管理界面触发:后台线程执行重启

    1. 普通重启:由事件循环执行 _hot_restart(), 快速复位组件, 不退出进程。
    2. 更新/降级(.update_pending 或 .rollback_pending):
       先调用 _shutdown_for_update() 安全关闭全部服务释放端口,
       在本进程内执行文件覆盖(更新或回滚),
       然后退出当前工作进程通知外层 Supervisor 守护重新拉起新代码进程。
       Supervisor 保持控制台前台所有权, 彻底解决更新后终端 stdin 无法输入和 Ctrl+C 无法终止的问题。
    """
    loop = _main_loop

    def _do_restart():
        global _restarting, _prompt_visible
        _restarting = True  # 立即抑制提示符输出、阻止输入分发
        _prompt_visible = False
        # 清除当前行提示符, 避免在日志或更新提示前残留
        sys.stdout.write("\r\x1b[K")
        sys.stdout.flush()

        update_marker = os.path.join(ROOT, ".update_pending")
        rollback_marker = os.path.join(ROOT, ".rollback_pending")
        if os.path.isfile(update_marker) or os.path.isfile(rollback_marker):
            # ===== WebUI 更新 / 回滚模式 =====
            if loop is not None and not loop.is_closed():
                try:
                    fut = asyncio.run_coroutine_threadsafe(_shutdown_for_update(), loop)
                    fut.result(timeout=30)
                except Exception as error:
                    shared.logger.warning(f"更新/回滚前关闭组件异常: {error}")

            # 1. 处理更新覆盖
            if os.path.isfile(update_marker):
                try:
                    with open(update_marker, "r", encoding="utf-8") as f:
                        pending_path = f.read().strip()
                except Exception:
                    pending_path = ""
                finally:
                    try:
                        os.remove(update_marker)
                    except Exception:
                        pass
                if pending_path and os.path.isfile(pending_path):
                    from version_manager.package import apply_archive, backup_dir, PackageError
                    try:
                        do_backup = True
                        try:
                            if os.path.exists(CONFIG_JSON):
                                with open(CONFIG_JSON, "r", encoding="utf-8") as f:
                                    _cfg = json.load(f)
                                    do_backup = bool((_cfg.get("updateConfig") or {}).get("autoBackup", True))
                        except Exception:
                            pass
                        if do_backup:
                            bp = backup_dir(ROOT)
                            print(f"  [更新] 已备份当前版本: {bp}")
                        copied = apply_archive(pending_path, ROOT)
                        print(f"  [更新] 已覆盖 {copied} 个文件，正在重启以加载新版本...")
                    except PackageError as e:
                        print(f"  [更新] 更新失败: {e}")

            # 2. 处理回滚覆盖
            if os.path.isfile(rollback_marker):
                try:
                    with open(rollback_marker, "r", encoding="utf-8") as f:
                        rollback_path = f.read().strip()
                except Exception:
                    rollback_path = ""
                finally:
                    try:
                        os.remove(rollback_marker)
                    except Exception:
                        pass
                if rollback_path and os.path.isfile(rollback_path):
                    from version_manager.package import rollback as do_rollback, PackageError
                    try:
                        used = do_rollback(ROOT, rollback_path)
                        print(f"  [回滚] 已回滚到: {used}，正在重启以加载回滚版本...")
                    except PackageError as e:
                        print(f"  [回滚] 回滚失败: {e}")

            # 3. 退出并由 Supervisor 重启
            if os.environ.get(ENV_SUPERVISED) == "1":
                os._exit(RESTART_EXIT_CODE)
            else:
                try:
                    subprocess.Popen([sys.executable, os.path.join(ROOT, "main.py")] + sys.argv[1:], cwd=ROOT)
                except Exception as error:
                    shared.logger.warning(f"更新进程启动失败: {error},请手动重启服务器")
                os._exit(0)
        if loop is not None and not loop.is_closed():
            try:
                fut = asyncio.run_coroutine_threadsafe(_hot_restart(), loop)
                fut.result(timeout=30)
            except Exception as error:
                shared.logger.warning(f"重启流程异常: {error}")

    threading.Thread(target=_do_restart, daemon=True).start()


async def _shutdown_for_update() -> None:
    """WebUI 更新模式专用:只关闭全部组件并释放端口,不重启

    之后由 _request_restart 启动新进程,新进程读取 .update_pending 执行更新。
    """
    global destroying
    destroying = False  # 复位防重入标志,允许执行关闭流程
    await destroy()


async def _hot_restart() -> None:
    """进程内热重启:在同一进程内关闭并重新启动所有服务器组件

    不退出进程、不启动新进程,终端输入循环不受影响。
    """
    global destroying, server, _restarting
    _restarting = True  # 短暂抑制输入分发(重启过程仅几百毫秒)
    try:
        # 复位防重入标志,允许执行关闭流程
        destroying = False
        await destroy()

        # 重新绑定 WebSocket 服务端(端口已释放)
        host = wsConfig.get("host") or None  # None = 监听所有接口
        port = wsConfig.get("port", 8800)
        server = await websockets.serve(
            connection_handler, host, port,
            compression=None,
            ping_interval=None,
            ping_timeout=None,
        )

        # 重新加载配置(含命令前缀等模块级变量)
        from lib.command import Command
        Command.reload_prefix()

        # 重新启动 Web 管理界面
        _start_webui()

        # 重新加载 Mod 定义
        if WANT_SAFE_MODE:
            shared.logger.warning("【安全模式】当前处于出厂安全模式 (--safe-mode)，跳过第三方 Mod 加载")
        else:
            await ServerModManager.load()
            await ClientModManager.load()

        # 重启看门狗守护
        try:
            from lib.watchdog import watchdog
            watchdog.start(asyncio.get_running_loop(), restart_handler=_request_restart)
        except Exception:
            pass

        shared.logger.info("服务器已重启")
    except Exception as error:
        shared.logger.error(f"热重启失败: {error}")
    finally:
        # 复位标志:允许最终退出时再次执行 destroy()
        destroying = False
        _restarting = False
        # 复位提示符状态:热重启期间日志钩子把 _prompt_visible 置 False 后
        # 因 _restarting 抑制了 _show_prompt,这里补一次确保提示符可见
        global _prompt_visible
        _prompt_visible = False
        _show_prompt()


# ===== 交互式终端提示符(CONSOLE_PROMPT 常量见顶部) =====
_restarting = False  # 重启/更新中,抑制提示符输出
_prompt_visible = False  # 提示符是否已在终端显示(防重复)


def _strip_mc_colors(text: str) -> str:
    """去除 Minecraft 颜色/格式代码(§0-§9, §a-§f, §k-§r 等)用于终端显示"""
    import re
    return re.sub(r"§.", "", text)


_console_listeners = []


def add_console_listener(listener):
    """添加控制台输出捕获监听器(供 WebUI 执行控制台指令时捕获实时输出)"""
    _console_listeners.append(listener)


def remove_console_listener(listener):
    """移除控制台输出捕获监听器"""
    try:
        _console_listeners.remove(listener)
    except ValueError:
        pass


def console_out(msg):
    """终端输出消息(自动去除 MC 颜色代码)"""
    global _prompt_visible
    _prompt_visible = False  # console_out 清除了当前行,提示符不再可见
    clean = _strip_mc_colors(str(msg))
    sys.stdout.write("\r\x1b[K")
    print(clean)
    for l in list(_console_listeners):
        try:
            l(clean)
        except Exception:
            pass


def _console_help():
    """显示帮助信息"""
    from lib.command import Command
    cp = Command.command_prefix
    console_out("可用命令:")
    console_out(f"  {cp}help       - 显示此帮助")
    console_out(f"  {cp}help <feature> - 显示特定功能帮助(如 {cp}help bot, {cp}help message)")
    console_out(f"  {cp}status     - 显示服务器状态")
    console_out(f"  {cp}list       - 列出所有客户端连接")
    console_out(f"  {cp}say <msg>  - 向主客户端发送消息")
    console_out(f"  {cp}cmd <cmd>  - 向主客户端发送命令")
    console_out(f"  /<cmd>     - 直接发送游戏命令(如 /list)")
    console_out(f"  <text>     - 作为聊天消息发送")
    console_out(f"  exit/quit  - 退出程序")
    console_out(f"  {cp}chat ...   - Mod 命令(如 {cp}chat help)")
    console_out(f"  {cp}bot ...    - 假人管理(如 {cp}bot start)")
    console_out(f"  {cp}message .. - 全体通知(如 {cp}message 服务器即将重启)")


def _console_help_feature(feature: str):
    """显示特定功能的帮助信息"""
    from lib.command import Command
    cp = Command.command_prefix
    
    feature_help = {
        "bot": [
            f"{cp}bot start          - 启动假人",
            f"{cp}bot stop           - 停止假人",
            f"{cp}bot spawn <name>   - 生成假人",
            f"{cp}bot remove <name>  - 移除假人",
            f"{cp}bot move <name>    - 移动假人",
            f"{cp}bot chat <msg>     - 假人发送聊天",
            f"{cp}bot list           - 列出假人",
            f"{cp}bot shell          - 进入假人交互模式",
        ],
        "message": [
            f"{cp}message <内容>     - 发送全体通知",
            f"{cp}message reload     - 重载定时公告配置",
        ],
        "chat": [
            f"{cp}chat <内容>        - AI 对话",
            f"{cp}chat reset         - 重置对话历史",
            f"{cp}chat cmd <内容>    - AI 命令模式",
        ],
        "music": [
            f"{cp}music join         - 加入收听",
            f"{cp}music exit         - 退出收听",
            f"{cp}music list         - 列出音乐",
            f"{cp}music search <词>  - 搜索音乐",
            f"{cp}music run <文件>   - 播放音乐",
            f"{cp}music next         - 下一首",
            f"{cp}music random       - 随机播放",
            f"{cp}music loop <模式>  - 循环模式",
            f"{cp}music stop         - 停止播放",
            f"{cp}music percussion <on|off> - 打击乐开关",
        ],
        "function": [
            f"{cp}function function <路径> - 执行函数文件",
            f"{cp}function loop <路径> <名称> <间隔> - 循环执行",
            f"{cp}function stop <名称> - 停止循环",
            f"{cp}function list        - 列出循环",
            f"{cp}function search <词> - 搜索函数",
        ],
        "tool": [
            f"{cp}tool search <词> [页码] - 搜索命令",
            f"{cp}tool send <内容>       - 发送消息",
            f"{cp}tool tellall <true|false> - 切换 tellAll 转发",
            f"{cp}tool cmd <命令>        - 执行游戏命令",
            f"{cp}tool ping              - 测试延迟",
            f"{cp}tool time              - 显示时间",
            f"{cp}tool start             - 显示启动信息",
            f"{cp}tool move              - 移动相关",
            f"{cp}tool reload            - 重载模组",
            f"{cp}tool mod <名称>        - 模组管理",
            f"{cp}tool exec <命令>       - 执行系统命令",
        ],
        "perm": [
            f"{cp}perm query [玩家]   - 查询权限",
            f"{cp}perm add <类型> <玩家> - 添加权限",
            f"{cp}perm remove <类型> <玩家> - 移除权限",
        ],
        "pos": [
            f"{cp}pos a [x y z]       - 设置 A 点",
            f"{cp}pos b [x y z]       - 设置 B 点",
            f"{cp}pos distance        - 计算距离",
            f"{cp}pos offset <x> <y> <z> - 偏移坐标",
            f"{cp}pos fill <方块> [替换] - 填充区域",
            f"{cp}pos copy            - 复制区域",
            f"{cp}pos paste           - 粘贴区域",
            f"{cp}pos cut             - 剪切区域",
            f"{cp}pos cancel          - 取消操作",
            f"{cp}pos status          - 显示状态",
            f"{cp}pos show            - 显示坐标",
        ],
        "ws": [
            f"{cp}ws connect <地址>   - 连接 WebSocket",
        ],
        "ezmatic": [
            f"{cp}ezmatic create <名称> - 创建结构",
            f"{cp}ezmatic preview      - 预览",
            f"{cp}ezmatic export       - 导出",
            f"{cp}ezmatic list        - 列出结构",
            f"{cp}ezmatic search <词>  - 搜索",
        ],
        "image": [
            f"{cp}image create <文件> - 生成像素画",
            f"{cp}image raw <文件>    - 原始模式",
            f"{cp}image list          - 列出",
            f"{cp}image search <词>   - 搜索",
        ],
        "morews": [
            f"{cp}morews connect <地址> - 连接",
        ],
        "spam": [
            f"{cp}spam attack         - 启动攻击",
            f"{cp}spam ad <内容>      - 设置广告",
            f"{cp}spam interval <秒>  - 设置间隔",
        ],
        "qq": [
            f"{cp}qq send <内容>      - 发送 QQ 消息",
            f"{cp}qq check            - 检查状态",
            f"{cp}qq toggle           - 切换开关",
        ],
    }
    
    feature = feature.lower()
    if feature not in feature_help:
        console_out(f"§c未知功能: {feature}")
        console_out(f"§7可用功能: {', '.join(sorted(feature_help.keys()))}")
        return
    
    console_out(f"§e=== {feature} 帮助 (前缀: {cp}) ===")
    for line in feature_help[feature]:
        console_out(f"  {line}")


def _console_status():
    """显示服务器状态"""
    uptime = int(time.time() - _start_time)
    h, m, s = uptime // 3600, (uptime % 3600) // 60, uptime % 60
    console_out(f"客户端连接数: {len(connections)}")
    console_out(f"运行时间: {h}h {m}m {s}s")
    console_out(f"WebSocket 端口: {wsConfig.get('port', 8800)}")
    console_out(f"Web 管理端口: {wsConfig.get('web_port', 18888)}")


def _console_list():
    """列出所有连接"""
    if not connections:
        console_out("当前无客户端连接")
        return
    for i, conn in enumerate(connections, 1):
        ip = conn.ws.remote_address[0] if conn.ws.remote_address else "unknown"
        role = "主客户端" if conn is Current.client else "副客户端"
        console_out(f"  {i}. {ip} ({role})")


def _show_prompt():
    """显示终端提示符(防重复:提示符已在行首时不重复输出)"""
    global _prompt_visible
    # 在非交互终端(如 GUI 重定向管道)或重启时不向 stdout 刷提示符
    if _restarting or _prompt_visible or not sys.stdout.isatty() or os.environ.get("EB_GUI"):
        return
    _prompt_visible = True
    sys.stdout.write(CONSOLE_PROMPT)
    sys.stdout.flush()


def _clear_prompt():
    """日志输出前清除当前行的提示符"""
    global _prompt_visible
    _prompt_visible = False
    if sys.stdout.isatty() and not os.environ.get("EB_GUI"):
        sys.stdout.write("\r\x1b[K")
        sys.stdout.flush()


# 注册控制台钩子:日志写 stdout 前清除提示符,写完后补回来
from lib.logger import set_console_hooks
set_console_hooks(before=_clear_prompt, after=_show_prompt)


async def _dispatch_console_command(text):
    """分发终端命令"""
    text = text.strip()
    if not text:
        return

    # 审计日志:记录终端输入
    from lib.logger import audit_log
    audit_log.append("terminal", "Terminal", text)

    # Bot Shell 模式:所有输入转发给 bot
    bot_queue = getattr(shared, "bot_shell_queue", None)
    if getattr(shared, "bot_shell_mode", False) and bot_queue is not None:
        bot_queue.put_nowait(text)
        return

    if text in ("exit", "quit", "stop"):
        # 触发优雅关闭:取消阻塞的 Future,让 finally 块执行 destroy()
        loop = _main_loop
        fut = _main_future
        if loop is not None and not loop.is_closed() and fut is not None and not fut.done():
            loop.call_soon_threadsafe(fut.cancel)  # type: ignore[union-attr]
        return

    # preview [蓝图名称/路径]: 本地离线 3D 预览(无需连接客户端)
    if text.startswith("preview") or text.startswith("$preview"):
        parts = text.split(maxsplit=1)
        target = parts[1].strip() if len(parts) > 1 else ""
        from lib.studio import preview_blueprint_locally
        try:
            out_file = preview_blueprint_locally(target=target, open_browser=True)
            console_out(f"已在默认浏览器打开 3D 离线蓝图预览: {out_file}")
        except Exception as e:
            console_out(f"蓝图预览失败: {e}")
        return

    # 以 / 开头:转发为游戏命令
    if text.startswith("/"):
        client = Current.client
        if client:
            try:
                data = await client.runCommand(text)  # type: ignore[misc]
                body = data.get("body", {})
                console_out(f"CMD {body.get('statusCode')} -> {body.get('statusMessage') or 'Null'}")
            except Exception as e:
                console_out(f"§cCMD 执行失败: {e}")
        else:
            console_out("§c无客户端连接")
        return

    # 以命令前缀开头:本地控制台命令
    from lib.command import Command
    Command.reload_prefix()
    cp = Command.command_prefix
    if text.startswith(cp):
        cmd = text[len(cp):].strip()
        captured_lines = []
        def _cap(m):
            captured_lines.append(str(m))
        add_console_listener(_cap)

        try:
            if cmd in ("help", "h", "?"):
                _console_help()
                return {"ok": True, "handled": True, "message": "\n".join(captured_lines) or "已显示帮助信息"}
            elif cmd.startswith("help "):
                feature = cmd[5:].strip()
                _console_help_feature(feature)
                return {"ok": True, "handled": True, "message": "\n".join(captured_lines) or f"已显示 {feature} 帮助信息"}
            elif cmd in ("status", "info"):
                _console_status()
                return {"ok": True, "handled": True, "message": "\n".join(captured_lines) or "已显示服务器状态"}
            elif cmd == "list":
                _console_list()
                return {"ok": True, "handled": True, "message": "\n".join(captured_lines) or "已显示客户端列表"}
            elif cmd.startswith("say "):
                msg = cmd[4:]
                if Current.client:
                    Current.client.tell(msg)
                    console_out(f"§a已发送: §f{msg}")
                    return {"ok": True, "handled": True, "message": f"已发送: {msg}"}
                else:
                    console_out("§c无客户端连接")
                    return {"ok": False, "handled": False, "message": "无客户端连接"}
            elif cmd.startswith("cmd "):
                c = cmd[4:]
                client = Current.client
                if client:
                    await client.runCommand(c)  # type: ignore[misc]
                    console_out(f"§a已执行: §f{c}")
                    return {"ok": True, "handled": True, "message": f"已执行: {c}"}
                else:
                    console_out("§c无客户端连接")
                    return {"ok": False, "handled": False, "message": "无客户端连接"}
            else:
                # 转发给服务端 Mod 执行(如 $chat、$spam 等)
                mod_cmd = f"{cp}{cmd}"
                handled = await ServerModManager.execute_terminal(mod_cmd)
                if not handled:
                    # 再尝试支持终端执行的客户端 Mod(如 $bot)
                    handled = await ClientModManager.execute_terminal(mod_cmd)
                if not handled:
                    console_out(f"§c未知命令: §f{cmd}, 输入 {cp}help 查看帮助")
                    return {"ok": False, "handled": False, "message": f"未知命令: {cmd}"}
                return {"ok": True, "handled": True, "message": "\n".join(captured_lines) or f"EB 指令已执行: {mod_cmd}"}
        finally:
            remove_console_listener(_cap)

    # 非命令文本:作为聊天消息发送给主客户端
    if Current.client:
        Current.client.tellAll(text)
    else:
        console_out("§c无客户端连接")


async def main():
    global server, _main_loop, _main_future
    _main_loop = asyncio.get_running_loop()
    host = wsConfig.get("host") or None  # None = 监听所有接口
    port = wsConfig.get("port", 8800)

    # 创建 WebSocket 服务端
    # 禁用压缩(MCBE 不支持 permessage-deflate)和 ping 保活(MCBE 不响应 ping)
    server = await websockets.serve(
        connection_handler, host, port,
        compression=None,
        ping_interval=None,
        ping_timeout=None,
    )

    # 启动 Web 管理界面(独立线程,不阻塞主流程)
    _start_webui()

    # 启动看门狗探针与自动自愈守护
    try:
        from lib.watchdog import watchdog
        watchdog.start(_main_loop, restart_handler=_request_restart)
    except Exception as e:
        shared.logger.warning(f"看门狗启动异常: {e}")

    # 加载服务端 Mod 和客户端 Mod 的静态定义
    if WANT_SAFE_MODE:
        shared.logger.warning("【安全模式】已激活出厂安全模式 (--safe-mode)，跳过第三方 Mod 加载，仅保留核心通信与 WebUI")
    else:
        await ServerModManager.load()
        await ClientModManager.load()
        shared.logger.info("Mod 加载完成")
    shared.logger.info("服务器已启动")
    try:
        from lib.webhook import webhook
        webhook.dispatch(
            "server_lifecycle",
            "info",
            "服务器已启动就绪",
            f"EnderBridge 服务端已成功启动，WebSocket 监听端口: {port}，WebUI 已就绪。",
            {"ws_port": port, "ws_name": wsConfig.get("name", "EnderBridge")},
        )
    except Exception:
        pass

    # 启用系统级文件锁，防止外部进程或攻击脚本在运行期间篡改核心配置文件
    try:
        from lib.file_lock import SystemFileLockManager
        locked_cnt = SystemFileLockManager.lock_core_system_files()
        shared.logger.info(f"系统级文件锁已就绪，已受保护核心文件: {locked_cnt} 个")
    except Exception as e:
        shared.logger.warning(f"系统级文件锁启用失败: {e}")

    # 启动玩家列表轮询任务(如果配置启用)
    asyncio.create_task(_player_list_polling_task())

    # 启动自动化定时任务计划调度器 (Task Scheduler)
    try:
        from lib.scheduler import task_scheduler
        asyncio.create_task(task_scheduler.run_loop())
    except Exception as e:
        shared.logger.warning(f"定时任务调度器启动异常: {e}")

    # 注入状态引用供游戏内命令(如 $help/$status/$list)使用
    shared.start_time = _start_time
    shared.connections_ref = connections

    # 启动终端交互式输入循环(独立线程,Windows 不支持 asyncio add_reader)
    def on_line(text):
        if _restarting:          # 重启中不处理任何输入
            return
        text = text.strip()
        task = asyncio.ensure_future(_dispatch_console_command(text))
        def _done(fut):
            try:
                fut.result()
            except Exception as e:
                console_out(f"§c错误: §f{e}")
            finally:
                _show_prompt()
        task.add_done_callback(_done)

    def stdin_loop():
        # 注意:不使用 _restarting 退出循环——热重启期间只短暂抑制输入分发,
        # 若在此退出则重启后终端将失去输入能力
        while True:
            try:
                line = sys.stdin.readline()
            except (EOFError, KeyboardInterrupt, ValueError, OSError):
                break
            if not line:
                break
            _main_loop.call_soon_threadsafe(on_line, line.rstrip("\n"))  # type: ignore[union-attr]

    threading.Thread(target=stdin_loop, daemon=True).start()

    # Ctrl+C 处理:Windows 下 await Future() 可能无法可靠捕获 KeyboardInterrupt
    # 用信号处理器取消阻塞的 Future,让 finally 块执行 destroy()
    import signal
    def _sigint(sig, frame):  # type: ignore[no-untyped-def]
        loop = _main_loop
        fut = _main_future
        if loop is not None and not loop.is_closed() and fut is not None and not fut.done():
            loop.call_soon_threadsafe(fut.cancel)  # type: ignore[union-attr]
    signal.signal(signal.SIGINT, _sigint)

    _main_future = asyncio.Future()
    try:
        await _main_future
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await destroy()


# ===== 关闭函数 =====
# 依次销毁 Mod、关闭 WebSocket 服务端、停止 Web 管理界面
# 防重入:重复调用直接忽略
destroying = False


async def destroy():
    global destroying
    if destroying:
        return
    destroying = True

    shared.logger.info("正在停止看门狗守护...")
    try:
        from lib.watchdog import watchdog
        watchdog.stop()
    except Exception:
        pass

    shared.logger.info("正在停止 Web 管理界面...")
    try:
        from lib.webhook import webhook
        webhook.dispatch(
            "server_lifecycle",
            "warning",
            "服务器正在关闭",
            "EnderBridge 收到停止信号，服务正在退出并清理资源与连接。",
            sync_timeout=3.0,
        )
    except Exception:
        pass
    try:
        from webui.server import stop_webui
        stop_webui()
    except Exception:
        pass

    shared.logger.info("正在关闭服务端 Mod...")
    ServerModManager.destroy()
    shared.logger.info("服务端 Mod 已关闭")

    shared.logger.info("正在通知客户端断开连接...")
    for client in list(connections):
        try:
            client.tell(f"§c{wsConfig.get('name', 'starws')} | §fSystem > §i已关闭连接")
        except Exception:
            pass
        try:
            await asyncio.wait_for(client.runCommand("/closewebsocket"), timeout=2)
        except Exception:
            pass
        try:
            await asyncio.wait_for(client.close(), timeout=2)
        except Exception:
            pass
    shared.logger.info("客户端通知已完成")

    shared.logger.info("正在关闭服务器...")
    try:
        if server is not None:
            server.close()
            await asyncio.wait_for(server.wait_closed(), timeout=5)
        shared.logger.info("服务器已关闭")
    except Exception:
        shared.logger.warning("服务器关闭异常, 正在强制退出")

    # 释放所有系统级文件锁
    try:
        from lib.file_lock import SystemFileLockManager
        SystemFileLockManager.unlock_all()
    except Exception:
        pass


def _run_supervisor() -> None:
    """主控守护进程:保持控制台前台所有权,在更新/降级或请求完整重启时自动拉起新进程,
    彻底避免旧进程退出导致 Windows 控制台 stdin 丢失或 Ctrl+C 无法终止的问题。
    """
    os.environ[ENV_SUPERVISED] = "1"
    target_cmd = [sys.executable, os.path.join(ROOT, "main.py")] + sys.argv[1:]
    while True:
        try:
            proc = subprocess.Popen(target_cmd, cwd=ROOT)
            ret = proc.wait()
        except KeyboardInterrupt:
            # 捕获用户在终端按下的 Ctrl+C, 等待子进程完成 destroy() 清理
            try:
                proc.wait(timeout=8)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            sys.exit(0)

        if ret == RESTART_EXIT_CODE:
            # 工作进程请求了重启(如 WebUI 更新/回滚覆盖了文件)
            time.sleep(1.0)
            continue
        else:
            sys.exit(ret)


if __name__ == "__main__":
    if os.environ.get(ENV_SUPERVISED) != "1" and not _is_oneshot_command():
        _run_supervisor()
    # 首次运行检查:is_first_run 为 True 时启动图形化配置向导(向导中可设置 Web 管理端口)
    # --load-without-config 模式跳过向导,直接使用默认配置运行
    # 放在 __main__ 块内:保证 import main 无副作用(CI 导入检查等场景可安全执行)
    if (is_first_run or WANT_GOTO_OOBE) and not WANT_LOAD_WITHOUT_CONFIG:
        shared.logger.info("检测到首次运行, 启动配置向导...")
        from lib.setup import start_setup_server
        try:
            asyncio.run(start_setup_server())
            shared.logger.info("配置已保存, 正在自动启动服务器...")
        except Exception as error:
            shared.logger.error(f"配置向导异常: {error}")
            close_log_streams()
            sys.exit(1)
        # 向导已基于模板生成新的 config.py:重新加载配置模块,
        # 使服务器启动代码使用用户在向导中保存的值(不退出,自动启动服务器)
        import importlib
        import config as _config_module
        importlib.reload(_config_module)
        wsConfig = _config_module.wsConfig
    try:
        asyncio.run(main())
    finally:
        close_log_streams()
        shared.logger.info("程序进程结束")
