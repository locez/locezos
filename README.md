# gentoo-config

Gentoo `/etc/portage` 配置管理仓库（单机声明式分层结构）。

## 目录分层

- `portage/make.conf`：编译器/链接器参数、并行度、镜像与全局跨包 USE
- `portage/repos.conf/`：仓库配置（`gentoo` / `eselect-repo` / `locez`）
- `portage/env/` & `portage/package.env/`：单包编译参数覆写（如 `sunshine`）
- `portage/package.mask/`：版本屏蔽（如 `kernel-7.3`）
- `portage/package.accept_keywords/`：`custom`、`steam`、`zz-autounmask`
- `portage/package.use/`：
  - `00-cpu-flags`：`cpuid2cpuflags` 自动生成（`make cpu-flags` 刷新）
  - `10-system`：硬件 USE_EXPAND、内核/引导、桌面与输入法底座
  - `20-apps`：主动选择的上层软件功能
  - `30-deps`：被动依赖适配（按触发源注释分组，方便定期清理）
  - `40-multilib`：所有 `abi_x86_32` 规则集中管理
  - `zz-autounmask`：Portage `--autounmask-write` 临时收件箱
- `world.snapshot`：`/var/lib/portage/world` 快照（`make pull` 自动更新）

## 刻意不托管的文件（由系统/工具自行维护）

`make.profile`、`cross-aarch64-unknown-linux-gnu`（`crossdev` 托管）、`profile/`、`savedconfig/`、`postsync.d/`、`sets/`、`binrepos.conf/`、`env/clang.conf`。

## 常用工作流

```bash
# 查看仓库与当前 /etc/portage 的差异（无需 sudo）
make apply-dry
make diff

# 首次应用前先备份，再同步到 /etc/portage
make backup
make apply

# 检查依赖与冗余规则
make check

# 当 emerge --autounmask-write 改了 /etc/portage 后，拉回仓库审阅并分拣
make pull
git diff
```
