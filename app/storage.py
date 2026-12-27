"""附件存储抽象层：后端可插拔 —— 本地磁盘（默认）+ S3 兼容对象存储（P2-9 已实现）。

逻辑键 storage_key 是相对存储根的「对象键」，例如：
    attachments/{owner_type}/{owner_id}/{uuid}{ext}
当前下载走 /uploads/{storage_key}（main.py 的 serve_upload 端点，本地后端即文件路径）。

设计要点：
- 业务表（Attachment.storage_key）与前端（/uploads/{key}）都只认「逻辑键」，
  物理存储完全封装在 StorageBackend 之后。
- 切换 S3 / OSS / COS 时，只需在 BACKENDS 注册一个新后端类（实现
  save_bytes / save_stream / delete_by_key / url_of / open_bytes / exists 六个方法），
  并把配置 STORAGE_BACKEND 设为对应名字；业务表、API、前端零改动。
- 本地后端保持「/uploads/{key} 即本地文件路径」的契约，serve_upload 直接读盘；
  对象存储后端可让 url_of 返回签名 URL，或仍走 serve_upload 代理（用 open_bytes 拉流）。

启用与切换（审计 P2-9；2026-09-10 补齐切换前置项）：
  1) BACKENDS 已注册 "s3"（S3 兼容：AWS S3 / MinIO / 阿里 OSS-S3 / 腾讯 COS），
     启用需 ``pip install boto3`` + ``STORAGE_BACKEND=s3`` + ``STORAGE_S3_*`` 配置；
  2) 下载端点已收敛：``main.py::serve_upload`` 用 ``local_path()`` 分流 —— 本地后端零拷贝
     FileResponse（保留 Range/ETag，PDF 预览的分段请求依赖它），对象后端经 ``open_bytes``
     代理回读。业务侧写入（附件 / 到货 / 打印底图 / 物资导入结果）全部经本模块，
     已无直写物理路径的旁路。
  3) 存量对象迁移（本地磁盘 → 对象存储）：``scripts/migrate_uploads_to_s3.py``（含回滚预案）。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import tempfile
import uuid
from typing import Callable, Protocol, runtime_checkable

from .config import MAX_UPLOAD_BYTES, settings, UPLOAD_DIR

logger = logging.getLogger("app.storage")


@runtime_checkable
class StorageBackend(Protocol):
    """存储后端统一契约。新增云存储只需实现此协议并注册到 BACKENDS。"""

    def save_bytes(self, storage_key: str, content: bytes) -> int:
        """写入 content，返回写入字节数。"""
        ...

    async def save_stream(self, storage_key: str, src) -> int:
        """从异步字节流（如 UploadFile 的 read 循环 / stream()）边收边写，返回总字节数。

        ⚠️ R-0320：这里原来是同步 `def`，但实现（Local/S3）都是 `async def` ——
        契约与实现不一致，mypy 于是把 `await save_stream(...)` 判成「await 一个 int」。
        """
        ...

    def delete_by_key(self, storage_key: str) -> None:
        """删除 storage_key 对应对象（不存在则忽略）。"""
        ...

    def url_of(self, storage_key: str) -> str:
        """返回可下载 url。"""
        ...

    def open_bytes(self, storage_key: str) -> bytes:
        """读取 storage_key 对应对象的全部字节（不存在应抛 FileNotFoundError）。"""
        ...

    def exists(self, storage_key: str) -> bool:
        """storage_key 对应对象是否存在。"""
        ...

    def local_path(self, storage_key: str) -> str | None:
        """本地后端的物理文件路径；不存在 / 越界 / 非本地后端一律返回 None。

        serve_upload 用它区分「可零拷贝回源（FileResponse，保留 Range/ETag）」与
        「须经 open_bytes 代理回读（对象存储）」两条路径。
        """
        ...


class LocalStorageBackend:
    """本地磁盘实现：storage_key 即 uploads/ 下的相对路径。"""

    def __init__(self, root: str) -> None:
        self._root = root
        os.makedirs(self._root, exist_ok=True)

    def _target(self, storage_key: str) -> str:
        return os.path.join(self._root, *storage_key.split("/"))

    def save_bytes(self, storage_key: str, content: bytes) -> int:
        if len(content) > MAX_UPLOAD_BYTES:
            raise ValueError("文件过大")
        target = self._target(storage_key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as f:
            f.write(content)
        return len(content)

    async def save_stream(self, storage_key: str, src) -> int:
        """从异步字节流边收边写，返回总字节数；内存占用与文件大小脱钩。

        超限（> MAX_UPLOAD_BYTES）时清理已落地的半成品文件并抛 ValueError，
        由调用方转 413。src 为异步可迭代对象（每次 yield 一个 bytes 分块）。
        """
        target = self._target(storage_key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        total = 0
        try:
            # 逐块写上传流：单块阻塞在微秒级；改 to_thread 会让每块一次线程切换，反而更慢
            with open(target, "wb") as f:  # noqa: ASYNC230
                async for chunk in src:
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise ValueError("文件过大")
                    f.write(chunk)
        except BaseException:
            # B1-02：不只是 ValueError —— 源流异常中断 / 磁盘写失败 / 请求被取消都会留下
            # 半成品；统一清理后原样抛出（CancelledError 属 BaseException，故捕获再抛）。
            if os.path.isfile(target):  # noqa: ASYNC240 —— 异常清理路径，单次 stat
                try:
                    os.remove(target)
                except Exception as e:  # noqa: BLE001  沙箱钩子可能抛非 OSError；残留可清理
                    logger.warning("清理超限半成品文件失败：%s | %s", target, e)
            raise
        return total

    def delete_by_key(self, storage_key: str) -> None:
        if not storage_key:
            return
        target = self._target(storage_key)
        if os.path.isfile(target):
            try:
                os.remove(target)
            except Exception as e:  # noqa: BLE001
                # 某些环境（如沙箱）会在系统层劫持 os.remove 并 fail-closed（可能抛
                # 非 OSError 异常），物理文件可能残留；一律仅告警不抛，避免阻断
                # DB 记录删除事务（D-18：原只捕 OSError，被非 OSError 穿透致 500）。
                # 残留文件由 scripts/cleanup_orphan_attachments.py 兜底清理。
                logger.warning("删除附件物理文件失败（可能残留）：%s | %s", target, e)

    def url_of(self, storage_key: str) -> str:
        return f"/uploads/{storage_key}"

    def open_bytes(self, storage_key: str) -> bytes:
        real = self.local_path(storage_key)
        if real is None:
            raise FileNotFoundError(storage_key)
        with open(real, "rb") as f:
            return f.read()

    def exists(self, storage_key: str) -> bool:
        return self.local_path(storage_key) is not None

    def local_path(self, storage_key: str) -> str | None:
        """物理路径（含路径穿越防护）；越界或非普通文件返回 None。"""
        base = os.path.realpath(self._root)
        real = os.path.realpath(self._target(storage_key))
        if real != base and not real.startswith(base + os.sep):
            return None  # 路径穿越防护
        return real if os.path.isfile(real) else None


class S3StorageBackend:
    """S3 兼容对象存储后端（AWS S3 / MinIO / 阿里 OSS-S3 / 腾讯 COS）。

    审计 P2-9：附件此前仅本地磁盘（容量硬顶、无法水平扩展、无服务端加密/版本/生命周期、
    备份只能依赖卷快照）。本后端实现同一 ``StorageBackend`` 契约，启用只需
    ``STORAGE_BACKEND=s3`` + ``STORAGE_S3_*`` 配置，业务表 / API / 前端零改动。

    ⚠️ ``boto3`` 是**可选依赖**，只在本后端被实际实例化时才导入；未安装时抛出可操作的
    RuntimeError（不拖累默认 local 部署的镜像体积与依赖面）。
    ⚠️ 本类只提供「能力」。**切换后端与存量数据搬迁是两件事**：已落本地磁盘的历史对象
    （``Attachment.storage_key``）不会自动搬到对象存储，需另行迁移脚本 + 回滚预案。
    """

    def __init__(
        self,
        *,
        bucket: str,
        region: str = "",
        endpoint_url: str = "",
        access_key: str = "",
        secret_key: str = "",
        prefix: str = "",
        addressing_style: str = "virtual",
        use_ssl: bool = True,
        presign_seconds: int = 0,
    ) -> None:
        if not (bucket or "").strip():
            raise RuntimeError(
                "STORAGE_BACKEND=s3 但未配置对象存储桶：请设置 STORAGE_S3_BUCKET"
            )
        try:
            import boto3
            from botocore.config import Config as BotoConfig
            from botocore.exceptions import ClientError
        except ImportError as e:  # pragma: no cover - 取决于部署是否安装可选依赖
            raise RuntimeError(
                "STORAGE_BACKEND=s3 需要 boto3（对象存储 SDK），当前环境未安装。"
                "请先执行：pip install boto3"
            ) from e

        self._bucket = bucket.strip()
        # 归一前缀为「以 / 结尾、无前导 /」（无前缀则为空串）
        p = (prefix or "").strip().strip("/")
        self._prefix = f"{p}/" if p else ""
        self._presign_seconds = max(0, int(presign_seconds or 0))
        self._ClientError = ClientError

        kwargs = dict(
            region_name=region or None,
            endpoint_url=endpoint_url or None,
            aws_access_key_id=access_key or None,
            aws_secret_access_key=secret_key or None,
            config=BotoConfig(s3={"addressing_style": addressing_style or "virtual"}),
        )
        # 显式端点（MinIO 等）由端点自身 scheme 决定协议；否则用 use_ssl 控制
        if not endpoint_url:
            kwargs["use_ssl"] = bool(use_ssl)
        self._client = boto3.client("s3", **kwargs)

    # ---- 内部工具 ----
    def _key(self, storage_key: str) -> str:
        return f"{self._prefix}{storage_key}"

    # ---- StorageBackend 契约 ----
    def save_bytes(self, storage_key: str, content: bytes) -> int:
        if len(content) > MAX_UPLOAD_BYTES:
            raise ValueError("文件过大")
        self._client.put_object(Bucket=self._bucket, Key=self._key(storage_key), Body=content)
        return len(content)

    async def save_stream(self, storage_key: str, src) -> int:
        """边收边写：先落地到内存/临时文件（超限即丢弃），再整块上传。

        boto3 是同步 SDK，无法在事件循环里 await；故在事件循环内收流（与本地后端
        同构的同步写），完成后在线程池中执行阻塞上传，避免阻塞事件循环。
        """
        spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
        total = 0
        try:
            async for chunk in src:
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise ValueError("文件过大")
                spool.write(chunk)
            spool.seek(0)
            await asyncio.to_thread(
                self._client.upload_fileobj, spool, self._bucket, self._key(storage_key)
            )
        finally:
            spool.close()
        return total

    def delete_by_key(self, storage_key: str) -> None:
        if not storage_key:
            return
        try:
            # S3 delete_object 幂等：对象不存在也返回成功
            self._client.delete_object(Bucket=self._bucket, Key=self._key(storage_key))
        except Exception as e:  # noqa: BLE001  与本地后端同策略：仅告警不抛，不阻断 DB 删除事务
            logger.warning("对象存储删除失败（可能残留）：%s | %s", storage_key, e)

    def url_of(self, storage_key: str) -> str:
        if self._presign_seconds > 0:
            try:
                return self._client.generate_presigned_url(
                    "get_object",
                    Params={"Bucket": self._bucket, "Key": self._key(storage_key)},
                    ExpiresIn=self._presign_seconds,
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("生成签名 URL 失败，回退 /uploads 代理：%s | %s", storage_key, e)
        # 默认走 serve_upload 代理，保持 /uploads/{key} 前端契约不变
        return f"/uploads/{storage_key}"

    def open_bytes(self, storage_key: str) -> bytes:
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=self._key(storage_key))
        except self._ClientError as e:
            if self._is_not_found(e):
                raise FileNotFoundError(storage_key) from e
            raise
        body = resp["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def exists(self, storage_key: str) -> bool:
        try:
            self._client.head_object(Bucket=self._bucket, Key=self._key(storage_key))
            return True
        except self._ClientError as e:
            if self._is_not_found(e):
                return False
            raise

    def _is_not_found(self, exc) -> bool:
        err = getattr(exc, "response", {}) or {}
        code = str((err.get("Error") or {}).get("Code") or "")
        status = err.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return code in ("NoSuchKey", "NoSuchBucket", "404", "NotFound") or status == 404

    def local_path(self, storage_key: str) -> str | None:
        """对象存储无本地路径 —— 恒 None（serve_upload 据此走 open_bytes 代理回读）。"""
        return None


def _make_local() -> StorageBackend:
    return LocalStorageBackend(UPLOAD_DIR)


def _make_s3() -> StorageBackend:
    return S3StorageBackend(
        bucket=settings.storage_s3_bucket,
        region=settings.storage_s3_region,
        endpoint_url=settings.storage_s3_endpoint_url,
        access_key=settings.storage_s3_access_key,
        secret_key=settings.storage_s3_secret_key,
        prefix=settings.storage_s3_prefix,
        addressing_style=settings.storage_s3_addressing_style,
        use_ssl=settings.storage_s3_use_ssl,
        presign_seconds=settings.storage_s3_presign_seconds,
    )


# 后端注册表：名字 -> 工厂。新增云存储只需在此加一项（无需改动任何调用方）。
# R-0320：原来写的是小写 `callable`（内置函数，不是类型）⇒ 表里取出的工厂"不可调用"。
BACKENDS: dict[str, Callable[[], StorageBackend]] = {
    "local": _make_local,
    "s3": _make_s3,  # S3 兼容对象存储（审计 P2-9）：需 pip install boto3 + STORAGE_S3_* 配置
    # 预留（将来补充具体 SDK 实现，调用方零改动）：
    # "oss": lambda: OssBackend(bucket=..., endpoint=...),
    # "cos": lambda: CosBackend(bucket=..., region=...),
}

_backend_cache: dict[str, StorageBackend] = {}


def get_storage_backend() -> StorageBackend:
    """按配置 STORAGE_BACKEND 返回后端单例（默认 local，未知值回退 local）。"""
    name = (getattr(settings, "storage_backend", "local") or "local").strip().lower()
    if name not in BACKENDS:
        logger.warning("未知 STORAGE_BACKEND=%r，回退到 local", name)
        name = "local"
    # B1-01：dict.setdefault 的默认值表达式每次都会求值（缓存命中也会新建后端/boto3 client）
    backend = _backend_cache.get(name)
    if backend is None:
        backend = BACKENDS[name]()
        _backend_cache[name] = backend
    return backend


# ---- 模块级兼容 API：保持对 attachments.py / 其它调用方的零改动 ----
def _ext_of(filename: str) -> str:
    """从文件名提取小写扩展名（含点），无扩展名返回空串。后端无关工具函数。"""
    return os.path.splitext(filename or "")[1].lower()


def storage_key_for(owner_type: str, owner_id: int, ext: str) -> str:
    """生成分层逻辑键（uuid 防冲突，天然支持多文件）。后端无关。

    ⚠️ **2026-09-21（`D25`）起：上传路径已改用 `storage_key_for_content`（内容寻址）**，
    本函数为**存量数据与兼容**而保留（老附件的键就是这种形态，仍能读、能删）。
    新代码**不要再用它** —— 它每次调用都产生新键 ⇒ 同一份文件重复上传必然各存一份。
    """
    name = f"{uuid.uuid4().hex}{ext}"
    return os.path.join("attachments", owner_type, str(owner_id), name).replace("\\", "/")


def sha256_hex(content: bytes) -> str:
    """内容的 sha256 十六进制摘要（内容寻址的键原料）。"""
    return hashlib.sha256(content).hexdigest()


def storage_key_for_content(sha256_value: str, ext: str) -> str:
    """**内容寻址**的逻辑键：同一份内容（且同扩展名）在任何 owner 下都得到**同一个键**。

    ⚠️ **这是 `D25`（2026-09-21 用户拍板）的核心**：用户的设计是
    「**数据库条目各存各（上传一次存一条），实体文件只保留一个**；
    只有该文件对应的数据库条目**全部删除**，实体文件才能物理删除」。
    于是：
      · `attachments` 行**照常每条上传建一行**（owner / 标签 / 标题各自独立 ⇒ 每行的
        **可见性**互不影响，因为 ACL 判定基于行、与物理文件无关）；
      · ⚠️ 但**「从 `storage_key` 反查是哪一行」是另一回事**：内容寻址下 1 键可被多行引用、
        且可跨 owner，而 `/uploads/{key}` 只拿得到键 ⇒ 反查必须**显式定义语义**（现为
        「**任一引用行有权限即可**」，见 `R-0087`）。**不得对这种反查用 `.first()`。**
      · 物理文件按内容共享 ⇒ **存储不随重复上传膨胀**；
      · 删除时必须**先判引用**（见 `app/attachment_store.py::delete_file_if_unreferenced`）。

    ⚠️ 键形如 `attachments/_blobs/<sha 前 2 位>/<sha><ext>`：
      · **仍以 `attachments/` 开头** —— `scripts/cleanup_orphan_attachments.py` 与
        `tests/api/test_storage_cutover_p2_9.py` 都以该前缀界定"受管键空间"，改前缀会打坏它们；
      · 分两级目录（同 git 的 objects）避免单目录堆积几十万文件；
      · `_blobs/` 与旧键的 `<owner_type>/<owner_id>/` **形状不同** ⇒ 可一眼区分存量与新增。
      · **扩展名参与键**：同内容不同扩展名（如 `.jpg` / `.jpeg`）**刻意不共享** ——
        两者 mime/预览语义不同，合并会让下载响应头与文件名对不上。
    """
    h = (sha256_value or "").strip().lower()
    return f"attachments/_blobs/{h[:2]}/{h}{ext}"


def save_bytes(storage_key: str, content: bytes) -> int:
    return get_storage_backend().save_bytes(storage_key, content)


async def save_stream(storage_key: str, src) -> int:
    return await get_storage_backend().save_stream(storage_key, src)


def delete_by_key(storage_key: str) -> None:
    return get_storage_backend().delete_by_key(storage_key)


def url_of(storage_key: str) -> str:
    return get_storage_backend().url_of(storage_key)


def open_bytes(storage_key: str) -> bytes:
    return get_storage_backend().open_bytes(storage_key)


def exists(storage_key: str) -> bool:
    return get_storage_backend().exists(storage_key)


def local_path(storage_key: str) -> str | None:
    """本地后端的物理路径（非本地后端 / 不存在 / 越界 → None）。"""
    return get_storage_backend().local_path(storage_key)
