#!/usr/bin/env python3
"""Preview and manage optional Alibaba Cloud HappyWan video tasks."""

import argparse
import datetime
import hashlib
import http.client
import ipaddress
import json
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from urllib import error, parse, request


REGIONS = {"cn-beijing", "ap-southeast-1", "ap-northeast-1", "eu-central-1", "us-east-1", "cn-hongkong"}
WORKSPACE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")
MAX_REQUEST = 1024 * 1024
MAX_RESPONSE = 1024 * 1024
MAX_DOWNLOAD = 2 * 1024 * 1024 * 1024
MEDIA_LIMITS = {"first_frame": 1, "last_frame": 1, "reference_image": 50,
                "reference_video": 10, "reference_audio": 10}
STATES = {"PENDING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELED", "UNKNOWN"}


class ServiceError(Exception):
    pass


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_request(req, timeout):
    return request.build_opener(NoRedirect()).open(req, timeout=timeout)


def public_https_url(value):
    if not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    try:
        parts = parse.urlsplit(value)
        host = (parts.hostname or "").casefold()
        if (parts.scheme != "https" or not host or "." not in host or host == "localhost"
                or host.endswith(".localhost") or parts.username or parts.password or parts.fragment
                or parts.port not in (None, 443)):
            return False
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            return True
    except ValueError:
        return False


def endpoint(workspace, region):
    if (not isinstance(workspace, str) or not WORKSPACE.fullmatch(workspace)
            or not isinstance(region, str) or region not in REGIONS):
        raise ValueError("业务空间 ID 或地域无效；请核对百炼控制台。")
    return f"https://{workspace}.{region}.maas.aliyuncs.com/api/v1"


def prepare(path):
    path = Path(path)
    if path.stat().st_size > MAX_REQUEST:
        raise ValueError("请求文件过大。")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) - {"model", "input", "parameters"}:
        raise ValueError("请求须包含 model、input 和可选 parameters，不能包含其他顶层字段。")
    if payload.get("model") not in ("happywan", "happywan-prime"):
        raise ValueError("model 须为 happywan 或 happywan-prime。")
    inputs = payload.get("input")
    if not isinstance(inputs, dict) or set(inputs) - {"prompt", "media"}:
        raise ValueError("input 只能包含 prompt 和 media。")
    prompt = inputs.get("prompt")
    if prompt is not None and (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 25000):
        raise ValueError("prompt 须为非空文字，最多 25000 字符。")
    media = inputs.get("media", [])
    if not isinstance(media, list) or len(media) > 70:
        raise ValueError("media 须为不超过 70 项的数组。")
    counts = Counter()
    for item in media:
        if (not isinstance(item, dict) or set(item) != {"type", "url"}
                or not isinstance(item.get("type"), str) or item["type"] not in MEDIA_LIMITS):
            raise ValueError("每项 media 必须有支持的 type 和 url。")
        if not public_https_url(item.get("url")):
            raise ValueError("此客户端仅接受服务可访问的 HTTPS 素材地址。")
        counts[item["type"]] += 1
        if counts[item["type"]] > MEDIA_LIMITS[item["type"]]:
            raise ValueError("某类素材数量超过服务支持的上限。")
    if not prompt and not media:
        raise ValueError("请至少提供提示词或媒体素材。")
    framed = bool(counts["first_frame"] or counts["last_frame"])
    referenced = bool(counts["reference_image"] or counts["reference_video"] or counts["reference_audio"])
    if framed and referenced:
        raise ValueError("首尾帧不能与参考图、视频或音频混用。")
    params = payload.get("parameters", {})
    supported = {"reference_task_type", "resolution", "ratio", "duration", "audio", "return_last_frame", "output_format", "watermark"}
    if not isinstance(params, dict) or set(params) - supported:
        raise ValueError("parameters 包含不支持的字段。")
    task_type = params.get("reference_task_type", "auto")
    if task_type not in ("auto", "reference", "edit", "extend"):
        raise ValueError("reference_task_type 无效。")
    if params.get("resolution", "1080P") not in ("480P", "720P", "1080P"):
        raise ValueError("resolution 须为 480P、720P 或 1080P。")
    ratio = params.get("ratio", "adaptive")
    if ratio not in ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"):
        raise ValueError("ratio 无效。")
    duration = params.get("duration", -1)
    if type(duration) is not int or (duration != -1 and not 2 <= duration <= 45):
        raise ValueError("duration 须为 -1 或 2 至 45 的整数秒。")
    for name in ("audio", "return_last_frame", "watermark"):
        if name in params and type(params[name]) is not bool:
            raise ValueError(name + " 须为布尔值。")
    output_format = params.get("output_format", "mp4")
    if output_format not in ("mp4", "mov"):
        raise ValueError("output_format 须为 mp4 或 mov。")
    if not referenced and task_type != "auto":
        raise ValueError("文生视频和首尾帧任务须使用 auto 模式。")
    if task_type in ("edit", "extend") and (not counts["reference_video"] or ratio != "adaptive"):
        raise ValueError("编辑或延长须提供参考视频，且 ratio 须为 adaptive。")
    if task_type == "edit" and duration != -1:
        raise ValueError("编辑视频时 duration 须为 -1。")
    if task_type == "extend" and any(counts[name] for name in ("reference_image", "reference_audio")):
        raise ValueError("延长模式只能使用参考视频。")
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    summary = {"model": payload["model"], "task_type": task_type, "media_counts": dict(counts),
               "duration": duration, "resolution": params.get("resolution", "1080P"),
               "ratio": ratio, "output_format": output_format}
    return body, summary


def api_key():
    key = os.environ.get("DASHSCOPE_API_KEY", "")
    if not key or key != key.strip() or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise ValueError("请通过环境变量 DASHSCOPE_API_KEY 提供密钥。")
    return key


def json_call(method, url, key, body=None):
    headers = {"Authorization": "Bearer " + key}
    if body is not None:
        headers.update({"Content-Type": "application/json", "X-DashScope-Async": "enable"})
    req = request.Request(url, data=body, headers=headers, method=method)
    try:
        with open_request(req, timeout=45) as response:
            raw = response.read(MAX_RESPONSE + 1)
    except error.HTTPError as exc:
        code = exc.code
        exc.close()
        raise ServiceError(f"服务返回 HTTP {code}。") from None
    except (error.URLError, TimeoutError, OSError, http.client.HTTPException):
        raise ServiceError("连接或读取失败，或请求超时。") from None
    if len(raw) > MAX_RESPONSE:
        raise ServiceError("服务响应过大。")
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ServiceError("服务没有返回有效 JSON。") from None
    if not isinstance(data, dict) or not isinstance(data.get("output"), dict):
        raise ServiceError("服务未返回任务信息，请检查服务控制台。")
    return data["output"]


def encoded_record(record):
    return (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def create_record(path, record):
    data = encoded_record(record)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    return data


def update_record(path, previous, record):
    if path.is_symlink() or not path.is_file() or path.read_bytes() != previous:
        raise ValueError("任务记录发生变化，未覆盖它。")
    fd, temporary = tempfile.mkstemp(prefix=".happywan-task-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(encoded_record(record))
            output.flush()
            os.fsync(output.fileno())
        if path.is_symlink() or path.read_bytes() != previous:
            raise ValueError("任务记录发生变化，未覆盖它。")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_record(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RESPONSE:
        raise ValueError("任务记录不存在、过大或是符号链接。")
    raw = path.read_bytes()
    record = json.loads(raw)
    if not isinstance(record, dict) or record.get("provider") != "Alibaba Cloud Model Studio":
        raise ValueError("任务记录格式不正确。")
    endpoint(record.get("workspace"), record.get("region"))
    if not isinstance(record.get("status"), str) or record["status"] not in STATES | {"submission_unconfirmed"}:
        raise ValueError("任务记录中的状态无效。")
    if record.get("status") != "submission_unconfirmed":
        if not isinstance(record.get("task_id"), str) or not TASK_ID.fullmatch(record["task_id"]):
            raise ValueError("任务记录中的任务 ID 无效。")
    if record.get("format") not in ("mp4", "mov"):
        raise ValueError("任务记录中的视频格式无效。")
    return raw, record


def submit(body, summary, path, workspace, region):
    base = endpoint(workspace, region)
    key = api_key()
    record = {"provider": "Alibaba Cloud Model Studio", "workspace": workspace, "region": region,
              "status": "submission_unconfirmed", "format": summary["output_format"],
              "created_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    before = create_record(path, record)
    output = json_call("POST", base + "/services/aigc/video-generation/video-synthesis", key, body)
    task_id = output.get("task_id")
    status = output.get("task_status")
    if (not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id)
            or not isinstance(status, str) or status not in STATES):
        raise ServiceError("服务未返回有效的任务 ID 和状态，请检查控制台。")
    record.update({"task_id": task_id, "status": status})
    update_record(path, before, record)
    return {"task_id": task_id, "status": status}


def refresh(path):
    before, record = read_record(path)
    if record.get("status") == "submission_unconfirmed":
        raise ValueError("提交状态未确认；请先检查服务控制台，勿重复提交。")
    base = endpoint(record["workspace"], record["region"])
    output = json_call("GET", base + "/tasks/" + record["task_id"], api_key())
    if (output.get("task_id") != record["task_id"] or not isinstance(output.get("task_status"), str)
            or output["task_status"] not in STATES):
        raise ServiceError("服务返回的任务 ID 或状态不正确。")
    record["status"] = output["task_status"]
    for key in ("video_url", "last_frame_url"):
        value = output.get(key)
        if value is not None and not public_https_url(value):
            raise ServiceError("服务返回的素材地址不受支持。")
        if value is not None:
            record[key] = value
    update_record(path, before, record)
    return {"task_id": record["task_id"], "status": record["status"],
            "video_ready": bool(record.get("video_url")), "last_frame_ready": bool(record.get("last_frame_url"))}


def download(path, destination, asset):
    _, record = read_record(path)
    if record.get("status") != "SUCCEEDED":
        raise ValueError("任务尚未成功，请先查询状态。")
    key = "video_url" if asset == "video" else "last_frame_url"
    url = record.get(key)
    if not public_https_url(url):
        raise ValueError("任务记录中没有可用的 HTTPS 下载地址。")
    expected = "." + record["format"] if asset == "video" else ".jpg"
    if destination.suffix.lower() != expected:
        raise ValueError("输出文件扩展名与所选素材不一致。")
    if destination.exists() or destination.is_symlink() or not destination.parent.is_dir():
        raise ValueError("输出文件已存在或输出目录不存在。")
    req = request.Request(url, method="GET")
    fd, temporary = tempfile.mkstemp(prefix=".happywan-media-", dir=destination.parent)
    try:
        size = 0
        prefix = b""
        digest = hashlib.sha256()
        with os.fdopen(fd, "wb") as output:
            try:
                with open_request(req, timeout=90) as response:
                    media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    if media_type in ("text/html", "application/json"):
                        raise ServiceError("下载地址没有返回媒体文件。")
                    while True:
                        chunk = response.read(128 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > MAX_DOWNLOAD:
                            raise ServiceError("下载文件过大。")
                        if len(prefix) < 32:
                            prefix = (prefix + chunk)[:32]
                        output.write(chunk)
                        digest.update(chunk)
            except error.HTTPError as exc:
                code = exc.code
                exc.close()
                raise ServiceError(f"下载返回 HTTP {code}。") from None
            except (error.URLError, TimeoutError, OSError, http.client.HTTPException):
                raise ServiceError("下载失败或超时。") from None
            valid = (len(prefix) >= 12 and prefix[4:8] == b"ftyp") if asset == "video" else prefix.startswith(b"\xff\xd8\xff")
            if not valid:
                raise ServiceError("下载内容与所选媒体格式不符。")
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary, destination)
        return {"asset": asset, "output": str(destination), "bytes": size, "sha256": digest.hexdigest()}
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("preview")
    preview.add_argument("--request", required=True)
    create = commands.add_parser("submit")
    create.add_argument("--request", required=True)
    create.add_argument("--task-file", required=True)
    create.add_argument("--workspace-id", required=True)
    create.add_argument("--region", choices=sorted(REGIONS), required=True)
    status = commands.add_parser("status")
    status.add_argument("--task-file", required=True)
    fetch = commands.add_parser("download")
    fetch.add_argument("--task-file", required=True)
    fetch.add_argument("--output", required=True)
    fetch.add_argument("--asset", choices=("video", "last-frame"), default="video")
    args = parser.parse_args(argv)
    try:
        if args.command in ("preview", "submit"):
            body, summary = prepare(args.request)
            result = summary if args.command == "preview" else submit(
                body, summary, Path(args.task_file), args.workspace_id, args.region)
        elif args.command == "status":
            result = refresh(Path(args.task_file))
        else:
            result = download(Path(args.task_file), Path(args.output), args.asset)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, ServiceError) as exc:
        print(str(exc), file=sys.stderr)
        if args.command == "submit" and Path(args.task_file).exists():
            print("若记录显示 submission_unconfirmed，请先核对控制台，勿自动重复提交。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
