# HappyWan 视频生成

用户选择阿里云百炼并已有可用账号时，可用附带的 Python 客户端请求 `happywan` 或 `happywan-prime`。
服务可按文字、首尾帧或图片／视频／音频参考生成视频，也支持编辑或延长已有视频。
具体模型权限、地域、素材限制和费用以[百炼官方接口说明](https://help.aliyun.com/zh/model-studio/happywan-video-generation-api-reference)为准。

提交会向外部服务发送提示词和素材地址，可能产生费用；先确认用户授权、预算和素材使用权。
同一任务的模型、业务空间、地域和 API Key 必须匹配。客户端只接受服务可访问的 **HTTPS 素材地址**，
不上传本地文件，也不直接接受其他地址或 Base64；有签名的地址可能暴露素材，按敏感程度保管。
预览不检查链接是否可访问，也不检查素材的真实时长、尺寸、编码或账号权限。

## 请求示例

把下面对象保存为项目中的 `request.json`，替换为真实内容。文生视频示例：

~~~json
{
  "model": "happywan",
  "input": {"prompt": "晨光中的产品缓慢旋转，镜头平稳推进。"},
  "parameters": {"resolution": "720P", "ratio": "9:16", "duration": 5, "audio": false}
}
~~~

首尾帧使用已授权的图片地址；也可只传其中一帧：

~~~json
{
  "model": "happywan-prime",
  "input": {
    "prompt": "镜头从包装过渡到产品特写。",
    "media": [
      {"type": "first_frame", "url": "https://example.com/start.png"},
      {"type": "last_frame", "url": "https://example.com/end.png"}
    ]
  },
  "parameters": {"resolution": "720P", "duration": 5, "return_last_frame": true}
}
~~~

多素材参考可组合 `reference_image`、`reference_video`、`reference_audio`。提示词里的“图1”“视频1”或“音频1”分别对应各类素材的顺序：

~~~json
{
  "model": "happywan",
  "input": {
    "prompt": "保持图1中的产品，参考视频1的镜头运动。",
    "media": [
      {"type": "reference_image", "url": "https://example.com/product.png"},
      {"type": "reference_video", "url": "https://example.com/motion.mp4"}
    ]
  },
  "parameters": {"reference_task_type": "reference", "resolution": "720P", "duration": 5}
}
~~~

首尾帧与多素材参考不能混用。`duration` 可用 `-1` 智能时长或 2 至 45 的整数秒；
`resolution` 为 `480P`、`720P` 或 `1080P`，`ratio` 可用 `adaptive`、`21:9`、`16:9`、`4:3`、`1:1`、`3:4` 或 `9:16`。
`audio` 控制成片音轨，`return_last_frame`、`watermark` 可选；`output_format` 为 `mp4` 或 `mov`。

视频编辑使用参考视频，`reference_task_type` 为 `edit`，`ratio` 必须为 `adaptive`，`duration` 必须为 `-1`：

~~~json
{
  "model": "happywan",
  "input": {
    "prompt": "将视频1改为清爽的手绘风格。",
    "media": [{"type": "reference_video", "url": "https://example.com/source.mp4"}]
  },
  "parameters": {"reference_task_type": "edit", "ratio": "adaptive", "duration": -1}
}
~~~

延长模式设为 `extend`，`ratio` 为 `adaptive`，素材仅使用 `reference_video`；用提示词说明延长方向。
单个请求最多 50 张参考图片、10 段参考视频和 10 段参考音频，总计不超过 70 项。
参考视频和音频分别总长不超过 45 秒；提交前用 `ffprobe` 或其他可用工具核对文件格式、时长和尺寸。
其他限制及计费方式以官方文档和实际账号为准。

## 预览、提交和取回

从技能目录执行。先离线预览，再用安全环境配置 `DASHSCOPE_API_KEY`；不要把密钥放入请求文件或任务记录。
下面的业务空间 ID 与地域是占位示例，须替换为账号实际值：

~~~bash
python3 scripts/happywan_video.py preview --request /path/to/request.json
python3 scripts/happywan_video.py submit --request /path/to/request.json --workspace-id your-workspace-id --region cn-beijing --task-file /path/to/task.json
python3 scripts/happywan_video.py status --task-file /path/to/task.json
python3 scripts/happywan_video.py download --task-file /path/to/task.json --output /path/to/video.mp4
~~~

如果设置了 `return_last_frame` 且结果提供尾帧，成功后可另行下载：

~~~bash
python3 scripts/happywan_video.py download --task-file /path/to/task.json --asset last-frame --output /path/to/last-frame.jpg
~~~

客户端不会自动重试或轮询。任务文件必须是新文件；提交超时或显示 `submission_unconfirmed` 时，
先到百炼控制台核对任务和费用，再决定是否重试。结果地址和任务 ID 通常只在 24 小时内有效，
及时保存结果。任务记录可能包含有签名的下载地址；客户端下载时不向素材地址发送 API Key，
遇到跳转会停止，输出文件不会覆盖现有文件。下载后用播放器和 `ffprobe` 检查实际内容、时长及音画。
