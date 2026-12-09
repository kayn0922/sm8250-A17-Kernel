# Skyward Recovery for sm8250 平板（enuma / elish）

[Skyward](https://github.com/kirklin/skyward) 是用 Rust 从零写的 recovery，GPL-3.0。
它**不替换内核**：只把原厂 recovery ramdisk 里的 recovery 服务换成自己，保留原厂 ramdisk 的
`init`、`adbd`、SELinux 策略和动态库。官方适配的都是 SM8550 以上的新旗舰，**本板（sm8250 平板）没有现成配置**，
所以这里自建了一份，并解决本板的一个结构性问题：

> **本板没有 recovery 分区**，recovery 在 `boot` 的 ramdisk 里（A/B，`bootctrl.kona`、`first_stage_ramdisk`）。
> 所以产物是 **boot 镜像**：原镜像的内核 + Skyward 的 ramdisk，铺满整个 boot 分区并以 AVB footer 收尾。
> 用 `fastboot boot` 临时启动，或 `fastboot flash boot` 常驻。

---

## 1. 它是怎么被构建出来的

`skyward-pack` 只肯在**原厂** recovery 镜像上打包——ramdisk 里还留着 TWRP 的 `twres/` 就直接拒绝。
本机没有原厂 recovery 包可取，因此链路是：

```
原厂 recovery ramdisk（TWRP 镜像本身即建立在它之上）
        │  skyward/prepare_base.py：剥掉 TWRP 加的 twres/、customzip/、sbin/ 等 118 项
        ▼
"stock-like" 底座（内核、header、cmdline、AVB footer 与 vbmeta 偏移原样保留）
        │  skyward-pack recovery：换上 skyward、加 system-init / device.toml / 字体 / 命令链接
        ▼
skyward-<date>-<device>.img   ← boot 镜像，128 MiB，带 AVB footer
```

剥掉的只是 TWRP 自己的树，原厂 ramdisk 的东西一个不动；`system/bin/recovery` 保留，
因为 packer 正是要覆盖它。底座里 `system/etc/init/hw/init.rc` 的 `on boot → class_start default`
会把 `service recovery /system/bin/recovery` 拉起，Skyward 由此接管。

还有一处必须一并处理：packer 会把 `system/bin/{7za,avbctl,resetprop,unzip,zstd}` 全部改成指向
`recovery` 的软链（`Ramdisk::link`），遇到**实体文件**就直接失败（`… is not a link`）。原厂 recovery
这五个都没有（它的 `unzip` 本来就是指向 `ziptool` 的软链），但 TWRP 把 `avbctl`（157 KB）和 magisk 的
`resetprop`（10 KB）作为真文件放了进来——第一次 CI 就停在这里。脚本现在把这五个路径上的实体文件一并剥掉，
软链原样留给 packer 改写。

`prepare_base.py` 还补两样原厂 recovery ramdisk 没给、缺了代价远大于本身的东西：

| 补的东西 | 为什么 |
|---|---|
| 顶层目录 `/metadata` | Skyward 最先只读挂载 `/metadata` 存自己的设置，**挂载前不建目录**；本底座没有这个目录，`mount` 直接 `ENOENT`，于是 `mount_partitions` 整条链断掉——super 不映射、`/vendor` 不挂、keymaster 起不来、`/data` 当然也就打不开 |
| `init.recovery.usb.rc` 的两行 | 见下 |

`init.recovery.usb.rc` 是这块板 recovery 自己的 USB 脚本（不是 AOSP 的 `init.usb.rc`）。它有两个毛病：

1. 在 `on fs` 里 `mount functionfs mtp` 之前**没有** `mkdir .../functions/ffs.mtp`。functionfs 只肯挂
   一个 gadget 里已有同名 function 的实例，所以这次挂载失败（`No such file or directory`），
   `/dev/usb-ffs/mtp` 一直是空目录，Skyward 的 `Port::open` 自然打不开 `ep0`。
2. `sys.usb.config=mtp,adb` 的规则把内核里的老 MTP function `mtp.gs0` 链进配置（f1），而 Skyward 的
   MTP 是自己在 functionfs 上实现的，必须链 `ffs.mtp`。

脚本因此插入 `mkdir ffs.mtp`、把 `mtp,adb` 的 f1 从 `mtp.gs0` 改成 `ffs.mtp`，`mtp.gs0` 仍保留在
`on fs` 里（本板其它配置可能用到，不链就没有副作用）。

`skyward-pack` 自己带的 `system/etc/init/skyward-mtp.rc` 在这块板上是**死代码**：它的触发条件是
`on fs && property:sys.usb.configfs=1`，而 `fs` 触发时 `sys.usb.configfs` 还是 0（脚本在 `on fs`
末尾才置 1），永远不满足；它的 `mtp,adb` 规则又会和本板脚本抢同一个配置。补丁 `0004` 把它改成纯说明，
绑定统一由本板脚本负责。

工作流：`.github/workflows/build-skyward.yml`

| 步骤 | 做什么 |
|---|---|
| Checkout Skyward | 取 `kirklin/skyward` 的指定 ref（`skyward_ref`） |
| 放配置 | 把 `skyward/device/<codename>.toml` 覆盖到 `devices/` |
| 工具链 | `rust-toolchain.toml` 指定的 1.100.0 + NDK r29 + cargo-ndk 4.1.2 |
| 三个产物 | `skyward`（aarch64）、`system-init`（静态）、`skyward-pack`（宿主机） |
| 底座 | 下载 `base_url`，按 `base_sha256` 校验 |
| 清洗 + 打包 | 见上面的链路，`skyward-pack list` 会打印最终 ramdisk 里的关键项 |
| 发布 | 打 zip + sha256，上 artifact，并按 `publish` 建 Release |

---

## 2. 跑之前：把底座镜像放到一个能下载的地方

底座是**整分区镜像**（128 MiB，末尾 `AVBf`）。GitHub 单文件上限 100 MiB，**不能提交进仓库**，
所以工作流从 `base_url` 下载。**底座已经传好，直接用它：**

```
https://github.com/kayn0922/sm8250-A17-Kernel/releases/download/skyward-base-enuma/twtp-enuma.img
```

（Release tag `skyward-base-enuma`，资产 `twtp-enuma.img`，134,217,728 字节。）换设备或换底座时，
按下面任一方式重新放置：

1. **本仓库 Release 资产**（推荐）：Releases → Draft a new release → 把镜像拖进去 → 发布，
   然后把 `https://github.com/kayn0922/sm8250-A17-Kernel/releases/download/<tag>/<file>.img` 填进 `base_url`。
2. 任意直链对象存储 / 网盘直链（必须 302 到文件本体，不能是要登录的页面）。
3. 自己的服务器。

当前工作流默认的 `base_sha256` 是这份 TWRP 镜像：

```
978120db50ce8e3737191266d4cdd76fcdac3d7d3218cff637fcb8c7314b752f  twtp-enuma.img
```

换底座就把它改掉，或留空（不校验）。

---

## 3. 跑

Actions → **Build Skyward Recovery** → Run workflow：

| 输入 | 默认 | 说明 |
|---|---|---|
| `device` | `enuma` | 读 `skyward/device/<codename>.toml` |
| `base_url` | — | 必填，见上 |
| `base_sha256` | TWRP 的 sha | 留空跳过校验 |
| `skyward_ref` | `main` | 分支 / tag / commit，建议锁 commit |
| `publish` | `true` | 成功后建 Release 并上传镜像 |

耗时主要在建 Rust：实测（ubuntu-26.04 runner、NDK r29）从派发到出包约 **5.5 分钟**，
其中编译 `skyward` + 静态 `system-init` + `skyward-pack` 约 4 分钟；缓存命中后更快。

已产出的镜像（可直接下载）。**用 06:23 这一版**，它带上了面板亮度补丁，已在真机上点屏验证：

```
https://github.com/kayn0922/sm8250-A17-Kernel/releases/download/skyward-48243087282/skyward-20261209-0623-enuma.zip
sha256 5672a37a3c463dcbc25bb4a2af580c0cd670ed95c652d3862ac9e0103958443a
```

之前那版（`skyward-20261209-0557`，sha256 `a456590a…`）能启动、adb 可用，但会因为面板亮度解析失败而退出，屏幕全黑。

镜像结构已逐项核对：`ANDROID!` v3、内核 50,833,424 字节与底座**逐字节相同**、ramdisk 约 50 MB
（LZ4 legacy，`02214c18`）、`system/bin/recovery` 10,531,880 字节、五个命令全为 `120755 → recovery`、
`skyward/{system-init,device.toml,MiSansVF.ttf,KirkMono-*}`、`task_profiles.json`、`skyward-mtp.rc` 齐备，
末尾 `AVBf` 落在 101,220,352、vbmeta 512 字节、rollback index 0（与底座一致），整 128 MiB。
Skyward 的动态依赖只有 `libdl/libm/libc`，均由原厂 ramdisk 的 bionic 提供。

---

## 4. 刷入与回退

```sh
# 只启动，不写入（推荐先这样验证）
fastboot boot skyward-<date>-enuma.img

# 需要常驻（本板没有 recovery 分区，Skyward 的“自动重新刷入”也就没有意义）
fastboot flash boot skyward-<date>-enuma.img
```

回退：把自己备份的原机 `boot.img` 刷回去

```sh
fastboot flash boot boot_stock.img
```

**先备份**：`boot`、`dtbo`、`persist`，以及 `/data`。刷错内核/镜像的表现是黑屏或卡开机，
但只要 bootloader 还在，`fastboot flash boot` 就能救回来。

---

## 5. 真机上大概率要迭代的三处

Skyward 的配置是数据，不改代码；第一次就全对的可能性不高，按现象改：

| 现象 | 改哪里 | 实测结论 |
|---|---|---|
| 黑屏但 adb 能用（`adb devices` 有设备，`dmesg` 里没有 `recovery failed`） | 显示走 DRM/KMS 的 `mode_properties`（Qualcomm DPU） | 本板**不是**这个问题：显示链路正常，卡在面板亮度解析 |
| 黑屏且 `dmesg` 有 `recovery failed: panel … gives its normal maximum as none of …` | 面板 DT 没有 Skyward 认识的三组「常规最大 / 满量程」属性 | **已修**：k81 面板只给 `mi,mdss-dsi-panel-max-brightness-clone=4095`（背光量程 2047），见 `skyward/patches/0001` |
| 界面能出但比例/字号不对 | `[display] density / width / height`，只影响渲染缩放，不影响启动 | — |
| 触摸无反应 | 内核触摸驱动是否编进内核（本 ramdisk 内只有 `exfat.ko`，说明其余是内建）。必要时在 `[modules] load` 里点名模块 | 实测可用（`NVT-ts` 已探到） |
| WLAN 页不可用、Skyward 无法在线更新 | 补 `[wlan]`：`qca_cld3_wlan` 模块 + `/sys/kernel/cnss/fs_ready` + `WCNSS_qcom_cfg.ini` 路径 | 未配置 |
| 震动没有 | 补 `[haptics]`（`/sys/class/qcom-haptics/lra_frequency_hz`） | 未配置 |
| `the data partition stays closed: the phone's own table says nothing about /data` | Skyward 只读 `/vendor/etc/fstab.qcom`、`/odm/etc/fstab.qcom`；本板的表只在 `/first_stage_ramdisk/fstab.qcom`（来自 `vendor_boot` 的 ramdisk，`fastboot boot` 时也在） | **已修**：`skyward-block` 的 `FILES` 增加第三个路径，见 `patches/0002` |
| `partitions not mounted: mount …/metadata on /metadata as erofs: No such file or directory` | `/metadata` 目录不存在，`mount` 返回 `ENOENT`；`mount_ro` 只在 `EINVAL/ENODEV` 时才换下一个文件系统，`ENOENT` 直接终止 | **已修并实测通过**：ramdisk 里补顶层 `/metadata` 目录后，`/dev/block/by-name/metadata` 以 `ext4 ro` 挂上，super 随之映射，`system/system_ext/vendor/odm/product/mi_ext` 全部挂载 |
| `file transfer did not start: open /dev/usb-ffs/mtp/ep0` | `init.recovery.usb.rc` 挂 functionfs 前没建 `ffs.mtp`，挂载失败；且 `mtp,adb` 链的是内核 `mtp.gs0` | **已修并实测通过**：`sys.usb.state=mtp,adb`，`/dev/usb-ffs/mtp/ep0` 存在，`dmesg` 里 `mtp: the computer configured the function`、`mtp: the computer opened a session` |
| `the data partition stays closed: look up android.hardware.security.keymint.IKeyMintDevice/default` | 本机 `/vendor` 只带 keymaster 4.0/4.1 **HIDL**（`/vendor/etc/vintf/manifest.xml` 只声明 `android.hardware.keymaster`），没有 keymint **AIDL** 服务；Skyward 0.5.2 只会打开 `android.hardware.security.keymint.IKeyMintDevice/default` | **未解**：keymaster 4.1 已随 `/vendor` 正常拉起，但 AIDL 键服务不存在，取键仍失败（`-2147483647`）。属上游能力缺口，见第 6 节 |

排错入口：Skyward 把失败原因显示在屏幕上，并且 `adb` 是 **root shell**（无需授权，注意安全）。
被 Skyward 改写过进程名的 `recovery` 进程可用 `readlink /proc/*/exe | grep recovery` 找到。

---

## 6. 已知边界

- **这不是官方支持的机型**。上游 README 的“支持的机型”里没有 sm8250，本目录的配置是按本板
  固件（TWRP-1 的 stock ramdisk、`/vendor` 布局、A/B、1600×2560 面板）推出来的第一版。
- 底座取自 **TWRP 镜像**，它本身建立在 Android 12.1（SDK 32）的 recovery 之上，而系统是 A17 移植包。
  recovery 只用得到 ramdisk 里的 init/adbd/库，通常无碍；若出现 keystore/解密类问题，优先怀疑这层版本差。
- **`/data` 解不开是能力缺口，不是配置问题**：本板 `/vendor` 是 2024-05 的旧 blobs，键服务只有
  keymaster 4.0/4.1（HIDL，`hwservicemanager` 里可见），没有 `android.hardware.security.keymint` 的
  AIDL 实现；上游 Skyward 0.5.2 的 `skyward-crypto::keymint` 只按 AIDL 服务名去 `servicemanager` 找，
  找不到就直接报 `look up …/default` 失败。要让 `/data` 可用，得给 Skyward 补一条 keymaster 4.x
  的 HIDL 通道（`/dev/hwbinder` + `hwservicemanager` + HIDL 报文），工作量远大于现有几个补丁。
- `skyward-pack` 会在镜像末尾写一个**未签名**的 AVB footer（描述符里分区名是 `recovery`，而这里刷的是 `boot`）。
  解锁状态下 bootloader 不校验摘要；**别在锁回去的设备上用**。
- 产物是 128 MiB（底座铺满 128 MiB），zip 后约 64 MiB。**本板 boot 分区实测是 192 MiB**（`partition-size:boot`
  = `0xC000000`），所以 `fastboot boot` 与 `fastboot flash boot` 都能用，但镜像只覆盖前 128 MiB。
- 真机验证到 2026-12-09（build `skyward-20261209-0648-enuma`，`fastboot boot`，未写任何分区）：
  界面点亮、触摸可用、`/metadata` 与 super 各分区挂载正常、MTP 与电脑成功建会话；`/data` 仍关闭（见上一条）。

---

## 7. 文件

```
.github/workflows/build-skyward.yml   云构建（参数化 device / base_url / ref / publish）
skyward/prepare_base.py               剥掉第三方 recovery 的树，保留 stock ramdisk 与 AVB 布局
skyward/patches/*.patch               上游尚未覆盖、本机必须的改动（checkout 后按序 git apply）
skyward/device/enuma.toml             平板 5 Pro 5G
skyward/device/elish.toml             平板 5 Pro WiFi（除代号/机型外与 enuma 相同）
skyward/README.md                     本文件
```
