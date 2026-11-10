# 直播全自动录制与切片归档 (Live Recorder)

## 📌 插件简介
`live.recorder` 基于 FFmpeg 底层流媒体管道，提供针对抖音直播流的 7x24 小时无人值守高画质无损录制、定时切片分卷、磁盘空间熔断防爆与智能归档管理。

## ✨ 核心特性
- **无人值守开播即录**：订阅 `room.sample` 房间样本事件，监控的主播一旦开播立即拉起录制管线，下播自动封包。
- **定时切片与无缝分割**：支持自定义切片时长（默认 30 分钟），按时间戳优雅切割，避免单个超大文件损坏或难以传输。
- **多档画质无损捕获**：支持原画 (`origin`)、超清 (`uhd`)、高清 (`hd`)、标清 (`sd`) 等自适应码率选择。
- **磁盘配额防爆熔断**：实时感知存储分区剩余容量，当可用空间低于最低阈值（默认 10 GB）时自动熔断新建录制任务并发出预警。

## 🛠 FFmpeg 环境准备

### 1. Windows 环境
1. 下载 FFmpeg 预编译包（支持 Zeranoe/Gyan 等静态发行版）。
2. 解压并将 `bin` 目录路径追加到系统的 `PATH` 环境变量中。
3. 或直接将 `ffmpeg.exe` 放置在本项目的 `tools/ffmpeg/ffmpeg.exe` 路径下，插件会自动优先探测。
4. 验证安装：
   ```cmd
   ffmpeg -version
   ```

### 2. Linux / macOS 环境
- Ubuntu / Debian:
  ```bash
  sudo apt-get update && sudo apt-get install -y ffmpeg
  ```
- CentOS / RHEL:
  ```bash
  sudo yum install -y ffmpeg
  ```
- macOS (Homebrew):
  ```bash
  brew install ffmpeg
  ```

## ⚙️ 切片保留与存储策略

### 1. 归档目录结构规范
```text
recordings/
  ├── {主播昵称}_{房间号}/
  │     ├── 20261109_120000_part1.mp4
  │     ├── 20261109_123000_part2.mp4
  │     └── ...
```

### 2. 插件配置项 (Config)
| 参数名 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `segment_minutes` | number | `30` | 录制切片周期（单位：分钟） |
| `video_quality` | select | `origin` | 录制画质等级 (`origin`/`uhd`/`hd`/`sd`) |
| `min_free_gb` | number | `10` | 磁盘最低可用保护阈值（单位：GB） |
| `auto_record_following` | bool | `true` | 是否自动录制正在关注的开播房间 |
