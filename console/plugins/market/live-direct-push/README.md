# 直播伴侣免装无人推流助手 (Live Direct Push)

## 📌 插件简介
`live.direct.push` 是专为抖音无人直播、OBS 深度定制与服务器推流设计的轻量化推流工具。通过免客户端抓取推流凭据与 RTMP 服务网关，实现纯净协议直推。

## ✨ 核心特性
- **免安装伴侣**：摆脱官方臃肿客户端依赖，轻量级提取推流地址与密钥。
- **推流凭证监控**：实时计算推流码剩余有效秒数，超期前及时提醒。
- **OBS / FFmpeg 完美适配**：一键生成定制推流指令，无缝对接各类推流软件及自动化流媒体转码机。
- **断线重连保障**：内置重连保护逻辑，网络波动时自动保持直播流不中断。

## 🛠 配置说明

### 1. OBS Studio 接入
1. 打开 OBS Studio，进入「控件 -> 设置 -> 直播」。
2. 将 **服务** 设置为 `自定义...`。
3. **服务器** 填写插件面板提取的 RTMP URL（例如 `rtmp://live-push.douyin.com/live/`）。
4. **推流码** 填写对应的密钥串。
5. 视频编码器推荐选用 `NVENC H.264` 或 `x264`，关键帧间隔设为 `2 秒`，音频采样率设为 `44.1kHz`。

### 2. FFmpeg 命令行推流范例
```bash
ffmpeg -re -stream_loop -1 -i "input.mp4" \
  -c:v libx264 -preset veryfast -b:v 4000k -maxrate 4500k -bufsize 8000k \
  -pix_fmt yuv420p -g 60 -c:a aac -b:a 128k -ar 44100 \
  -f flv "rtmp://live-push.douyin.com/live/YOUR_STREAM_KEY"
```

## ⚙️ 插件配置项 (Config)
| 参数名 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `rtmp_url` | string | `rtmp://live-push.douyin.com/live/` | 默认 RTMP 服务器地址 |
| `stream_key` | string | `""` | 推流密钥 |
| `push_mode` | string | `ffmpeg` | 默认推流模式 (`ffmpeg` / `obs` / `custom`) |
| `auto_reconnect` | bool | `true` | 断流后是否开启自动重连 |
