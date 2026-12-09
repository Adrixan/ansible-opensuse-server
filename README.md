# Ansible openSUSE Tumbleweed Server & Laptop Provisioning

Modular, production-ready Ansible playbook designed for automated provisioning, software deployment, power management, and desktop environment configuration on **openSUSE Tumbleweed**.

---

## 🛠 Features & Architecture

* **Modular Feature-Flag Architecture**: Every subsystem is decoupled into a compact, single-responsibility role controlled via booleans in `group_vars/all.yml` or runtime CLI flags (`-e "enable_<role>=true"`).
* **Idempotent Playbook Execution**: Follows strict Ansible best practices with TDD verification, check-mode support (`--check`), and full idempotency.
* **openSUSE Tumbleweed Ready**: Optimized for Tumbleweed's rolling release model, featuring PEP 668 pip isolation handling, PipeWire audio integration, and vendor-priority codec alignment via Packman.
* **Always the Latest Release, No Version Pins**: roles install zypper packages with `state: present` and `system_update` keeps the whole system at the latest snapshot with `zypper dup` (Tumbleweed does not support per-package upgrades), flatpaks are updated, npm prefixes and uv tools are updated on every run, and GitHub downloads resolve the latest stable release (`github_release` helper role) and are verified against the sha256 digest in the release metadata. npm overrides force vulnerable transitive dependencies to their `latest` release; uv overrides only cap a major version where a tool breaks on the next one. `npm audit` still gates every Node prefix, so a run fails when the newest release has a known vulnerability.

---

## 📦 Role Catalog

### ⚙️ System & Core Infrastructure
* **`system_update`**: Installs `topgrade` upgrade utility via zypper, refreshes package repositories, and executes system-wide updates (`zypper dup`).
* **`ssh_hardening`**: Key-only sshd baseline drop-in (`/etc/ssh/sshd_config.d/10-hardening.conf`); SSH keys themselves live in yadm.
* **`desktop_defaults`**: System-wide default browser for web links (`/etc/xdg/mimeapps.list`), so Chromium installed for MCP, Playwright and Marp never takes over.
* **`dns_setup`**: Configures system-wide DNS-over-HTTPS via `dnscrypt-proxy` on `127.0.0.1:53` matching Firefox's RethinkDNS TRR endpoint (`https://sky.rethinkdns.com/1-5apwaaejaebrciqbftqiaacugaqaaaai`), forwards `.intern` and `.local` queries to active DHCP resolvers via NetworkManager dispatcher, and points NetworkManager global DNS to `127.0.0.1`.
* **`luks_usb_key`** / **`luks_usb_key_sdboot`**: Unlock the root LUKS volume from a keyfile on a USB stick (GRUB on BIOS laptops, systemd-boot with `sdbootutil`), with the passphrase as fallback when the stick is absent.
* **`power_management`**: Laptop power tweaks (powertop dropped 2026-11-18). On a Dell XPS 13 9310 it also installs `rearm-wake-gpes.service`, which restores USB-C hotplug after hibernate.
* **`fan_control`**: Quiet fan curve for Dell and Alienware laptops whose fan only the SMM BIOS interface drives (`dell_smm_hwmon`; built on the Alienware M11x, BIOS A05). `fan-curve` (`/usr/local/libexec`, unit `fan-curve.service`, tests in `tests/test_fan_curve.py`) reads the CPU temperature from coretemp (no SMM) and keeps the fan off until `fan_control_on` (58 C), low from there, high from `fan_control_high` (68 C), back to low at `fan_control_high_off` (62 C) and off at `fan_control_off` (50 C). A fan state write is an SMM call that holds every core for about 1.6 s on the M11x, so the daemon writes only on a state change (less cooling only `fan_control_dwell` seconds after the last write) and rewrites a state at most every 2 minutes when the fan disagrees (the BIOS keeps its own curve, fan on at 53 to 57 C, and never reports it through `pwm1`). Failsafe: unreadable temperature, stop, crash or watchdog kill leave the fan on high (`ExecStopPost=fan-curve --failsafe`). `fan_control_runtime_watchdog` (default `2min`) lets systemd pet the chipset watchdog (`iTCO_wdt`), so a hang in the firmware reboots the machine. Removes the old KDE autostart that ran `i8kmon`. Enabled on m11x.
* **`bluetooth_setup`**: Installs `bluez`, firmware packages, and enables system Bluetooth services.
* **`printing_setup`**: Installs CUPS printing stack, PDF backends, deploys `printers.conf`, and manages `cups.service`.

### 🐚 Base Software & Command-Line Tools
* **`base_software`**: Baseline system utilities and filesystem tools (`zellij`, `neovim`, `htop`, `git`, NTFS/exFAT drivers).
* **`python_environment`**: Provisions Python 3 alternatives, `pip`, and installs Tesseract language data; retired pip CLIs (`manly`) are uninstalled.
* **`shell_environment`**: Interactive shell setup including Zsh (set as the target user's login shell), Yadm dotfile manager, Topgrade updater, FZF, Ripgrep, and NCDU.
* **`cli_tools`**: Specialized CLI applications (`tealdeer` for tldr pages; retired: npm `tldr`, pip `tmuxp`, the `tintin++` source build).
* **`github_cli`**: GitHub CLI (`gh`), the GitHub Security Lab extension `gh secure` (newest commit past the 24 h cooldown via `gh-extension-sync`, pinned so `gh extension upgrade --all` cannot skip the cooldown; topgrade-nightly post hook `45-gh-extensions`), and `gh-repo-baseline` (`status|apply [--all|REPO...] [--dry-run]`): a default-branch ruleset that blocks force pushes and deletion (no required reviews), private vulnerability reporting, secret scanning with push protection, Dependabot alerts and security updates, CodeQL default setup; public-only features are skipped on private repositories. With `github_cli_baseline_timer` a daily user timer applies it to every owned repository; exclusions live in a private JSON config.
* **`ai_workstation`**: Provisions the unified AI environment across Antigravity, Claude Code, and OpenCode: MCP server runtimes (`uv tool` servers with a daily `ai-mcp-tools-update.timer`, global npm servers, zypper `chromium` for Playwright), the 0600 secrets file `~/.config/ai/env`, a read-only `docker-socket-proxy` on `127.0.0.1:2375` where Docker is installed, a local TLS 1.3 ECH reverse proxy (`dragtokens-ech-proxy.service` on `127.0.0.1:4097` built with Go 1.27) so OpenCode's Bun runtime connects to `dragtokens.com` using Encrypted Client Hello (`HTTPS` DNS record from `127.0.0.1:53`), a shared MCP service (`mcp-shared.service`: one `mcp-proxy` on `127.0.0.1:8790` runs the stateless stdio servers once for every harness session, at `/servers/<name>/mcp`, with Host header validation and a launcher that skips servers whose binary, secret or path is missing; includes a read-only Garmin Connect server, skipped until `garmin-mcp-auth` has stored its tokens), shell environment and user lingering (`loginctl enable-linger`, `ai_workstation_linger`) so remote-control servers and timers run without a login. Agent instructions (`~/.config/ai/AGENTS.md` and its harness symlinks), skills and harness configs (`~/.config/ai/claude-plugins`, `mcp_config.json##template`, `opencode.json##template`) are owned by yadm, and this repository never tracks or deploys agent instructions; the role renders the templates with the secrets and registers the Claude Code plugins `workstation-mcp` (core), `workstation-dev` and `workstation-research` (switched off per directory with `enabledPlugins` in `.claude/settings.json`). `DRAGTOKENS_API_KEY` feeds the DragTokens provider in OpenCode (plan agent `gpt-6-astra`, build agent `gpt-6.1-sol`). Supply new secrets via environment, e.g. `NEXTCLOUD_HOST=… NEXTCLOUD_USERNAME=… NEXTCLOUD_PASSWORD=… ansible-playbook main.yml -e enable_ai_workstation=true`; existing values are kept from `~/.config/ai/env`. A tmpfiles.d rule (`/etc/tmpfiles.d/tmp-tool-leftovers.conf`) empties browser profiles and package-runner dirs in `/tmp` once they are a day old.
* **`ai_desktop`**: Installs Claude Desktop only with `enable_claude_desktop=true` (off by default; from Anthropic's signed apt repository, signature and checksums verified), Claude Code (official native installer), Google Antigravity Desktop (from Google's official release repository, size and CRC32C verified), Google Antigravity CLI (`agy`, official native installer), and OpenCode CLI (official V2 native installer into `~/.opencode/bin`; migrates V1 installs and replaces the former npm global `opencode-ai`; `opencode-restart-stale-server` restarts the background server after an update), with daily systemd timers keeping all five up to date and only the newest version of each installed.


### 🎨 Desktop & Graphical Applications
* **`desktop_fonts`**: Installs Adobe Source Code Pro, Source Sans Pro, and Source Serif Pro typography packages.
* **`graphical_environment`**: Core desktop software suite (`MozillaFirefox`, `MozillaThunderbird`, `partitionmanager`, `gwenview`, `ark`, `tigervnc` VNC viewer).
* **`desktop_messaging`**: Removes legacy zypper repository/packages and installs Signal Desktop client via Flatpak (`org.signal.Signal`).
* **`multimedia_codecs`**: Configures high-priority Packman repository and installs unrestricted audio/video codecs (`ffmpeg`, `vlc`, `gstreamer-plugins-*`).
* **`office_suite`**: Installs full LibreOffice productivity suite, Okular PDF viewer, pandoc from the latest upstream release (verified against the GitHub release digest) and Marp CLI in `/opt/marp-cli` (latest release, whole tree updated on every run, npm overrides force vulnerable transitive dependencies to their latest release, `npm audit` gates the role, wrapper uses the system Chromium).

### 📦 Containers & Application Packaging
* **`docker`**: Installs Docker engine, container utilities, and manages `docker.service`.
* **`flatpak_setup`**: Installs Flatpak daemon and configures the Flathub remote repository.
* **`obsidian`**: Installs Obsidian knowledge management app via Flatpak (automatically includes `flatpak_setup`).
* **`zotero`**: Installs Zotero via Flatpak, creates a default profile if Zotero never ran, installs Better BibTeX from the latest upstream release (verified against the GitHub release digest) into the profile, keeps the flatpak updated and enforces the local API, UTF-8 BibTeX export and the citekey format through `user.js`. Zotero sync login and the Better BibTeX auto-export stay manual.

### 🧹 Package policy
* **`workstation_packages`**: Removes the apps dropped on 2026-11-18 (list in the role defaults) through a guarded helper (`files/pkg-policy.py`: a zypper dry run first, refused when the removal would take any other package along) and adds a zypper lock for each, so pattern recommends, role runs and ws-sync never bring them back. Per-host exceptions: `workstation_packages_keep`. With `workstation_packages_align=true` (m11x) it also installs what schulpc installed on purpose plus every Flatpak app, read from the ws-sync state in `~/sync/ai/ws-sync` (boot chain, kernels, firmware and patterns excluded).
* **`journald`**: Caps the persistent journal (`SystemMaxUse`, default `1G`) with a drop-in and vacuums it once.
* **`virtualbox`**: VirtualBox with openSUSE's prebuilt host modules (`virtualbox-kmp-default`; no `vboxconfig` builds) and the `vboxusers` group. `vbox-kernel-guard` (before every `update-system` run through the `topgrade_nightly` pre-update hook, and every 6 h by timer) holds `kernel-default*` newer than the installed kernel with a zypper lock while the repos have no KMP build for the newest kernel, and drops its own lock once the KMP is there (Tumbleweed snapshot 2026-11-19 shipped kernel 7.3.4 with the KMP still on 7.3.3). `vbox-extpack-sync` keeps the Oracle Extension Pack on the installed version: a path unit on the package, a boot run and the post-update hook download it from download.virtualbox.org, check it against `SHA256SUMS` and install it only while its license matches `virtualbox_extpack_license_sha256` (a changed PUEL text is refused until accepted). Enabled on xps13, run on demand.

### 📱 Android Build Toolchain
* **`android_build`**: User-space toolchain for the Android apps under `~/.local/share/android` (paths fixed by the app repos and the kit's `scripts/env.sh`; `JAVA_HOME` and `ANDROID_HOME` stay per repo, never global). A read-only planner (`files/android_toolchain_plan.py`, tests in `tests/test_android_toolchain_plan.py`) looks up the newest stable releases at the vendors and applies the 24-hour cooldown; the role then installs the Eclipse Temurin JDK (`jdk-21`, SHA-256 from the Adoptium API), the command-line tools (`sdk/cmdline-tools/latest`, the build listed on developer.android.com with its SHA-256, cross-checked with the SHA-1 of Google's repository XML) and the sdkmanager packages from `android_build_sdk_packages` (sdkmanager checks the SHA-1 of the repository XML; Google publishes no SHA-256 for them). It accepts the SDK licences (`android_build_accept_licenses`), creates the AVDs from `android_build_avds` once (default `sg-phone` in `~/.android/avd`), creates the kit lock files `gradle.lock` and `emulator.lock`, swaps JDK, command-line tools and packages only while those locks are free, sets `~/.android/adbkey` to 0600 and gives the user KVM access (kvm group where `/dev/kvm` is not world-writable). Play upload keys (`~/.local/share/play-upload-keys`) are never touched. Enabled on schulpc and xps13; schulpc runs it every night through `topgrade_nightly` (`topgrade_nightly_ansible_roles` in its inventory), where it reports `changed=0` until a release passes the cooldown and waits for the gradle and emulator locks before any swap; xps13 runs it on demand.

### 🖥️ Services & Daemons
* **`syncthing_daemon`**: Configures Syncthing continuous file synchronization daemon.
* **`docker_pi_hole`**: Containerized Pi-hole DNS ad-blocker deployment.
* **`plex_server`**: Media server deployment (`plexmediaserver`).
* **`rdp_server`**: Remote desktop environment configuration (`xrdp`).
* **`irc_bouncer`**: ZNC IRC bouncer deployment.
* **`rclone_backup`**: Cloud storage sync and backup tooling.
* **`transmission_daemon`**: BitTorrent client service (`transmission-daemon`).

---

## 🚀 Usage Guide

### Syntax Verification
```bash
ansible-playbook main.yml --syntax-check
```

### Dry-Run Check Mode
```bash
ansible-playbook main.yml --check -e "enable_base_software=true enable_shell_environment=true"
```

### Provision Local Host
Run selected roles directly on `localhost`:
```bash
sudo ansible-playbook main.yml -e "enable_multimedia_codecs=true enable_office_suite=true"
```

---

## 📄 License

Distributed under the MIT License. See `LICENSE` for details.