# How to Build Lightweight Alpine Linux Hosts for an Arista cEOS VXLAN/EVPN Containerlab

**December 25, 2026 · Updated December 26, 2026**

A practical, copy-and-paste runbook for your existing Ubuntu containerlab server. It covers Docker maintenance, creating a small reusable Linux endpoint image, SSH, LLDP discovery, deployment, memory measurement, application-level testing across a VXLAN/EVPN fabric, and optional IPFIX/sFlow analytics with GoFlow2 and ClickHouse.

## Start here — shortest path on your existing server

**Existing production lab:** `~/containerlabs/clab-via-remote/sea_datacenter.clab.yml`. This is the only lab to automatically redeploy after clearing the server. The exact destroy-all / deploy-only-SEA commands are under Sections 4.1–4.4. Do not use cleanup for routine restarts.

**New development lab:** `~/containerlabs/arista_dc_lab_vxlan_evpn` (assumed to be under your existing containerlabs directory). Build and deploy this new topology deliberately when you are ready; keep it separate from SEA. The running lab is now confirmed as `name: alpine-topology` in `alpine-topology.clab.yml`. Your latest terminal prompt was in `~/docker_images/alpine_netlab/netlab-endpoints/alpine-topology`; if the topology is actually stored there, use that directory rather than the previously planned one. Do not move a deployed topology or its generated lab directory without first saving and backing up its configurations.

**Reusable Alpine image project:** `~/docker_images/alpine_netlab/netlab-endpoints`. Build the image and run the independent smoke test here. The topology mounts only the public key from this directory. **LLDP update:** the existing `netlab-host:1.0` build did not include LLDP. Build the updated Dockerfile as `netlab-host:1.1` (Section 6), add topology-level LLDP startup commands (Sections 7–9), and follow Section 8.4 to enable discovery in the currently running lab or upgrade safely. Keep the original image for rollback.

You have already completed the Docker package-source investigation. **Sections 2–5 are mostly optional maintenance and reference material, not steps that must all be completed before building the Alpine image.**

First confirm the Docker daemon works and check for any active lab containers:

```bash
docker version
docker ps
containerlab version
```

If Docker responds normally, proceed to **Section 6: Create the reusable endpoint image**. If you receive a Docker socket permission error, repeat the Docker commands with sudo; do not change socket permissions.

If you choose to upgrade to the current upstream candidate first, save and stop active lab workloads as appropriate because the upgrade may restart Docker. Since your package source has already been confirmed, you only need:

```bash
sudo apt update
sudo apt install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
docker version
docker ps
docker image ls
```

Inspect the transaction before accepting it. You do not need to install the alternative Ubuntu docker.io packages, add another repository, or uninstall Docker. The APT candidates may change after an update; no need to force a particular version. See Sections 2–4 for backups and troubleshooting if needed.

| Section | What to do |
|---|---|
| 2. Server inventory | Already done for your Docker package source; retain for reference |
| 3. Docker upgrade | Optional |
| 4. Containerlab and production lab management | Check that it works; save/destroy/redeploy only the intended topology; upgrade separately only if needed |
| 5. Docker basics | Reference material, not mandatory commands |
| **6. Custom Alpine image** | **Start here: build SSH and LLDP-enabled image** |
| 7. Two-host smoke test | Recommended before deploying into the fabric |
| 8. EVPN integration | Add single-homed endpoints; install/verify LLDP in the existing lab |
| 9. MLAG/LACP | Add dual-homed and optional trunked endpoints |
| 10. Application/traffic tests | Validate the real data-plane paths |
| 11. Observability | Optional IPFIX/sFlow, GoFlow2 and ClickHouse |
| 12–15. Operations | Resource monitoring, maintenance, troubleshooting and cheat sheet |

```text
Official Alpine base image
       |
       v
Your Dockerfile + SSH startup/config files
       |
       |  docker build (pulls Alpine automatically if needed)
       v
netlab-host:1.1 — one reusable local image
       |
       |  containerlab deploy
       v
Host1   Host2   Host3   Host4   MLAG-host   ...
```

Build one image, run many independent containers from it. You do not need a manual `docker pull` before building; the Dockerfile's FROM instruction pulls the base as needed. The ClickHouse and flow collector containers are separate optional services — do not install them in every Alpine endpoint.

---

## 1. Your environment and the plan

You reported the following:

| Item | Value |
|---|---|
| Ubuntu server hostname | `ubuntu` |
| User | `$USER` |
| Production lab directory | `~/containerlabs/clab-via-remote` |
| Production topology | `~/containerlabs/clab-via-remote/sea_datacenter.clab.yml` |
| New VXLAN/EVPN lab directory | `~/containerlabs/arista_dc_lab_vxlan_evpn` (assumed parent; adjust if different) |
| New topology filename | `alpine-topology.clab.yml` |
| Running development lab name | `alpine-topology` |
| Updated endpoint image tag | `netlab-host:1.1` (original 1.0 remains available) |
| Docker image and archive directory | `~/docker_images` |
| Alpine image build directory | `~/docker_images/alpine_netlab/netlab-endpoints` |
| Alpine SSH public-key mount source | `~/docker_images/alpine_netlab/netlab-endpoints/keys/lab.pub` |
| Earlier lab working directory (not the designated production lab) | `~/containerlabs/josh_ac3` |
| Ubuntu APT repository | 22.04 LTS (Jammy) |
| Docker version | 29.5.2, build 79eb04c (reported before upgrade) |
| Docker package source | Official Docker APT repository (docker-ce) |
| Available Docker candidate | 29.10.2 at the time of your APT output |
| containerd.io | 2.2.4 installed, 2.4.3 candidate at the time of your APT output |
| Kernel | 5.15.0-191-generic |
| Architecture | x86_64 (amd64) |
| Network OS | Arista cEOS-lab 4.37.1F planned image |
| Orchestration | containerlab |

Your APT output shows the Jammy (Ubuntu 22.04) package source and an existing official Docker CE installation. APT listed available package versions, not multiple installed Docker engines. Docker 29.5.2 is already sufficient for this lab. The upgrade is optional; do not reinstall Docker or configure a second package repository just to build the image. Verify your actual installed version with `docker version`.

**Design decision:** use cEOS for switches, Alpine for ordinary hosts. The endpoint image has SSH, LLDP discovery via `lldpd`, networking tools, and Python for a simple HTTP server, but no desktop, systemd, or permanently running application servers. All endpoints share the same image layers on disk; their running processes consume separate memory.

Create and test the hosts independently of the EVPN configuration, then attach them to the new Arista VXLAN/EVPN lab. Keep the existing SEA production lab and its configuration separate.

```text
Fabric links:
  Spine1 <--> Leaf1     Spine2 <--> Leaf1
  Spine1 <--> Leaf2     Spine2 <--> Leaf2

Endpoint links:
  H1 --- Leaf1 --- H2   H3 --- Leaf2 --- H4

VLAN 10 / VNI 10010: H1 and H3
VLAN 20 / VNI 10020: H2 and H4
```

This is a logical illustration; both leaves should have the appropriate underlay connections to both spines. Your existing EOS configuration determines the actual topology, VNIs, VRFs, and gateways.

### What an Alpine host can do

- SSH in using your own public key.
- Ping IPv4 and IPv6 addresses.
- Inspect interfaces, neighbors, routes, MTU, DNS and TCP/UDP ports.
- Advertise and discover directly attached switches using LLDP on fabric-facing interfaces.
- Act as an iPerf3 TCP/UDP client or server.
- Run a lightweight headless HTTP server with Python.
- Capture packets using tcpdump.
- Generate traffic that traverses your leaf/spine fabric.
- Dual-home a host over LACP or static link aggregation to an MLAG pair (Section 9).
- Run Python scripts or small additional Linux applications.

All commands below are intended to run **on the Ubuntu server**, not your Mac, unless explicitly noted. The commands use `sudo` for Docker and containerlab consistently; if your account is already authorized to run them without sudo, you may omit it.

---

## 2. Inventory your Ubuntu server before making changes

```bash
cd ~/docker_images

cat /etc/os-release
uname -m
uname -r
docker --version
sudo docker version
containerlab version
free -h
df -h /
```

`docker --version` shows the client version; `docker version` also checks the daemon (server). Confirm the daemon is running:

```bash
sudo systemctl status docker --no-pager
sudo docker info
sudo docker ps -a
sudo docker image ls
sudo docker system df
```

Check which method originally installed Docker:

```bash
command -v docker
dpkg-query -W docker-ce docker-ce-cli docker.io containerd.io containerd 2>/dev/null
apt-cache policy docker-ce docker.io containerd.io
snap list docker 2>/dev/null || true
```

Interpret the output:

- `docker-ce` installed: Docker's upstream APT packages.
- `docker.io` installed: Ubuntu's distribution packages.
- Docker listed by snap: a Snap installation; do not mix it with APT Docker packages.
- None of the above: investigate the installation method before upgrading.
- If multiple installations appear, resolve which daemon and CLI are active before proceeding.

Your pasted APT output already confirms docker-ce and containerd.io from Docker's Jammy repository, with docker.io shown as Installed: (none). The inventory commands above are retained as a reference for future hosts.

### Preserve the existing lab before an upgrade

An Engine upgrade can restart the daemon and interrupt running labs or other containers. Arrange a maintenance window and avoid changing a shared or production server without coordination.

1. Save any running switch configurations you care about, for example by entering `write memory` on the EOS CLI.
2. Copy your topology YAML, startup configs, scripts, and other important lab files to a backup location. Check which cEOS configurations are persisted in your lab directory.
3. Record your installed versions and images:

```bash
mkdir -p ~/docker_images/pre-upgrade
sudo docker version > ~/docker_images/pre-upgrade/docker-version.txt
containerlab version > ~/docker_images/pre-upgrade/containerlab-version.txt
sudo docker image ls > ~/docker_images/pre-upgrade/docker-images.txt
sudo docker ps -a > ~/docker_images/pre-upgrade/docker-containers.txt
```

If you have a locally imported, hard-to-replace cEOS image, optionally export a backup. First find its exact repository and tag:

```bash
sudo docker image ls | grep -i ceos
```

Then set the variable below to the actual image name and tag, **replacing the example if needed**. The optional Docker image backup goes under your docker_images directory; your original cEOS archive and checksum remain untouched.

```bash
CEOS_IMAGE='ceos:4.37.1F'
sudo docker image save -o "$HOME/docker_images/pre-upgrade/ceos-backup.tar" "$CEOS_IMAGE"
```

This can use significant disk space. A Docker image export does not back up container writable layers, mounted directories, volumes, or switch configuration. Back those up separately if needed. If the server is a VM, a coordinated snapshot can also be valuable.

To restore an image later:

```bash
sudo docker image load -i "$HOME/docker_images/pre-upgrade/ceos-backup.tar"
```

Do **not** delete `/var/lib/docker`, run `docker system prune -a`, or remove packages indiscriminately to perform a normal Docker upgrade.

## 3. Upgrade Docker Engine

### Option A — existing upstream Docker packages (confirmed for your server)

Use this option only if `docker-ce` is installed.

```bash
sudo apt update
apt-cache policy docker-ce docker-ce-cli containerd.io
apt list --all-versions docker-ce
```

Compare the `Installed` and `Candidate` versions. If the candidate is suitable and newer, read the applicable [Docker Engine release notes](https://docs.docker.com/engine/release-notes/) and review the proposed upgrade:

```bash
sudo apt-get -s install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

The `-s` simulates the transaction. Examine any removals or unexpected upgrades. Once satisfied:

```bash
sudo apt install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

This installs/upgrades the engine, client, container runtime, and the Buildx and Compose plugins from your configured repositories. Ubuntu's APT will prompt before applying changes. If the candidate equals the installed version, you are already current for that repository; do not downgrade.

For exact-version pinning, select a version from `apt list --all-versions docker-ce` and follow the [official Ubuntu installation documentation](https://docs.docker.com/engine/install/ubuntu/). Do not assume that a version shown in an example is compatible with your Ubuntu release.

### Option B — Ubuntu's docker.io package

If `docker.io` is installed instead:

```bash
sudo apt update
apt-cache policy docker.io
sudo apt-get -s install --only-upgrade docker.io
sudo apt install --only-upgrade docker.io
```

This updates Docker using Ubuntu's channels, which may offer a different version than Docker's upstream repository.

If you intentionally want to migrate to `docker-ce`, use the official Docker installation instructions for your confirmed Ubuntu codename, including conflicting-package removal and signed APT repository setup. Treat that as a separate planned migration with backups; do not install both packaging families on the same daemon.

### Option C — Snap or other installation

If the inventory shows Snap, review `snap info docker` and the proposed available channel before using `sudo snap refresh docker`. If Docker was installed manually or using another mechanism, use that installation's supported upgrade path. Do not run Options A or B blindly.

### Optional troubleshooting — HashiCorp APT signing-key warning (your Ubuntu server)

During `sudo apt update` you reported `NO_PUBKEY FC9CA96ACA026560` for `https://apt.releases.hashicorp.com`. This is the **HashiCorp/Vagrant repository**, not Docker. The repository's index was not refreshed, but other repositories can still refresh normally. Do not disable signature verification or reinstall Docker to address it.

You checked the configured repository and found this exact entry:

```text
/etc/apt/sources.list.d/vagrant.list:1:deb [arch=amd64] https://apt.releases.hashicorp.com jammy main
```

That is an old unscoped APT entry. HashiCorp's official [Linux package indexes documentation](https://apt.releases.hashicorp.com/index.html) publishes the current signing-key fingerprint:

```text
D55C 0D1A C78A 8D81 26CB 631C FC9C A96A CA02 6560
```

The final 16 hexadecimal digits match the missing key ID. Use the following scoped keyring repair on your confirmed Jammy/amd64 server. The subshell exits before installing any key if the downloaded public key's primary fingerprint does not match HashiCorp's published fingerprint. It also backs up the existing repository entry before updating it; it does not add a duplicate repository.

```bash
(
  set -e
  KEY_TMP=$(mktemp -d)
  trap 'rm -rf "$KEY_TMP"' EXIT

  curl -fsSL https://apt.releases.hashicorp.com/gpg -o "$KEY_TMP/hashicorp.asc"
  EXPECTED=D55C0D1AC78A8D8126CB631CFC9CA96ACA026560
  ACTUAL=$(gpg --batch --show-keys --with-colons "$KEY_TMP/hashicorp.asc" |
    awk -F: '$1=="pub"{p=1;next} p && $1=="fpr"{print $10;p=0}')
  if [ "$ACTUAL" != "$EXPECTED" ]; then
    echo "HashiCorp signing key fingerprint mismatch; no changes made."
    exit 1
  fi
  echo "HashiCorp signing key fingerprint verified: $ACTUAL"

  gpg --batch --dearmor -o "$KEY_TMP/hashicorp.gpg" "$KEY_TMP/hashicorp.asc"
  sudo install -m 0644 "$KEY_TMP/hashicorp.gpg" /usr/share/keyrings/hashicorp-archive-keyring.gpg

  sudo cp -a /etc/apt/sources.list.d/vagrant.list \
    "/etc/apt/vagrant.list.backup-$(date +%Y%m%d-%H%M%S)"

  echo 'deb [arch=amd64 signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com jammy main' |
    sudo tee /etc/apt/sources.list.d/vagrant.list

  sudo apt update
)
```

This assumes the source file still contains just the HashiCorp entry you showed and that `curl` and `gpg` are already installed. Inspect the file first if it has changed; don't overwrite unrelated repository entries. If HashiCorp rotates the key again, consult its official documentation and confirm the new fingerprint before changing the expected value. A failed fingerprint check must be investigated, not bypassed.

Once `apt update` completes without the HashiCorp warning, continue with the optional Docker upgrade. If you no longer use Vagrant or other HashiCorp packages, you could instead intentionally disable the single repository entry after backing it up, but the scoped-key repair above retains your access to the repository.

### Validate after the upgrade (all options)

For an APT-managed rootful daemon:

```bash
sudo systemctl is-active docker
sudo docker version
sudo docker info
sudo docker run --rm hello-world
sudo docker image ls
sudo docker ps -a
docker buildx version
docker compose version
```

A successful hello-world run confirms that Docker can pull an image and execute a container. Compare your cEOS images with the inventory saved earlier. If Docker is not active, inspect the service before attempting other changes:

```bash
sudo systemctl status docker --no-pager
sudo journalctl -u docker -n 100 --no-pager
```

These service commands assume an APT-installed system daemon; Snap, rootless Docker, or Docker Desktop may use different service management.

> **Permissions:** Membership in the `docker` group effectively grants root-level access to the host. If your account already has that access, you may omit sudo. Otherwise, keep using sudo. Never make the Docker socket world-writable. Do not create new privileged group memberships on a shared server without approval.

## 4. Check containerlab and manage the designated production lab

```bash
containerlab version
containerlab --help
sudo containerlab inspect --all
```

If containerlab is already working with your cEOS lab, you can leave it alone for now. Docker and containerlab upgrades are independent changes; test them separately.

If you installed containerlab from an APT repository and want to upgrade it:

```bash
sudo apt update
apt-cache policy containerlab
sudo apt-get -s install --only-upgrade containerlab
sudo apt install --only-upgrade containerlab
containerlab version
```

Run the package upgrade only if APT lists containerlab as installed with an appropriate candidate. Otherwise, consult the [containerlab installation documentation](https://containerlab.dev/install/) for your original installation method and the release notes for any topology or cEOS compatibility changes. You don't need a full quick-setup script if Docker is already installed.

### 4.1 Designated production lab — SEA data center

**Only this lab should be brought back up when you clear the server:**

```text
~/containerlabs/clab-via-remote/sea_datacenter.clab.yml
```

"Production" means your primary, long-lived personal lab, not an actual production network. Other lab topologies, including the new Arista DC development lab, may remain on disk, but do not redeploy them unless you explicitly need them.

Set a shell variable that works regardless of the current directory. Confirm the topology path exists before taking down running labs:

```bash
SEA_TOPO="$HOME/containerlabs/clab-via-remote/sea_datacenter.clab.yml"
ls -l "$SEA_TOPO"
grep '^name:' "$SEA_TOPO"
sudo clab inspect --all
```

The YAML filename and its top-level `name:` are different concepts. Confirm the actual SEA name in its topology and in `clab inspect`. The later EVPN/MLAG/flow examples refer to the separate new development lab using the confirmed `LAB=alpine-topology` and node names such as leaf1 and host1; substitute real values if that topology differs. `clab` is the shorthand for `containerlab`; use the full command if the shorthand is unavailable.

### 4.2 Save and protect existing configuration before destruction

If the SEA lab is currently deployed, save its device configurations before destroying any labs:

```bash
sudo clab save -t "$SEA_TOPO"
```

For cEOS, this invokes the device's configuration-save operation. Check the command output for failures. Preserve any other running lab's important configurations using its own explicit topology path before destroying all labs. Back up your topology YAML, startup-config files, and other configuration artifacts that matter. The standard destroy command preserves generated lab directories, but it does not make unsaved running configuration or temporary Alpine container filesystem changes persistent.

If you have attached a separately managed GoFlow2 collector (Section 11) or another service to the management network, export any wanted logs and detach or remove that collector before deleting its network. Alternatively, use `--keep-mgmt-net` when you deliberately need to retain the management bridge.

### 4.3 Destroy ALL running labs, then deploy ONLY the production lab

Run this only when you're ready to interrupt every running containerlab lab. If there are no other running labs, skip destroy-all and deploy only the SEA lab; if it is already deployed and you merely want to restart it, use Section 4.4 instead.

```bash
SEA_TOPO="$HOME/containerlabs/clab-via-remote/sea_datacenter.clab.yml"
if [ -f "$SEA_TOPO" ]; then
  sudo clab destroy --all --graceful && sudo clab deploy -t "$SEA_TOPO"
else
  echo "SEA topology file not found; no labs destroyed."
fi
```

The destroy-all operation normally prompts for confirmation; review the listed labs before accepting. `--graceful` asks containerlab to attempt graceful shutdown before removing containers. The `&&` prevents deployment if the destroy operation reports a failure. Some containerlab versions may not support every optional flag; check `clab destroy --help` for your installed version.

Afterward, verify that only the intended lab has been deployed:

```bash
sudo clab inspect --all
sudo clab inspect -t "$SEA_TOPO"
sudo docker ps
```

Compare the results against the SEA topology name and expected nodes. `docker ps` can also show unrelated, manually started containers; `clab destroy --all` does not remove those. All locally imported cEOS and Alpine images remain available.

If you have already destroyed all labs, simply run:

```bash
sudo clab deploy -t "$HOME/containerlabs/clab-via-remote/sea_datacenter.clab.yml"
```

### 4.4 Restart or manage only the production lab in the future

Use explicit topology paths for everyday operations. A targeted redeploy will not stop any other active lab; use the destroy-all workflow only if you actually want to clear the entire server.

```bash
SEA_TOPO="$HOME/containerlabs/clab-via-remote/sea_datacenter.clab.yml"

# Save, inspect, and deliberately restart this lab only.
sudo clab inspect -t "$SEA_TOPO"
sudo clab save -t "$SEA_TOPO"
sudo clab redeploy -t "$SEA_TOPO"
sudo clab inspect -t "$SEA_TOPO"
```

Run save only while the lab is running, and verify that it succeeds before redeploying. If the lab is not running, use `clab deploy -t "$SEA_TOPO"` instead. The redeploy command effectively destroys and deploys that topology again while keeping its lab directory. When you add nodes/links or change interface addressing, use a targeted redeploy after backing up the existing configuration.

| Command | Result |
|---|---|
| `sudo clab inspect --all` | List deployed labs and their nodes |
| `sudo clab save -t "$SEA_TOPO"` | Save supported device configurations in the running SEA lab |
| `sudo clab destroy --all` (or `-a`) | Remove all deployed labs, keeping generated lab directories |
| `sudo clab destroy --all --graceful` | Attempt graceful shutdown of all labs before removing them |
| `sudo clab destroy -t "$SEA_TOPO"` | Destroy only the SEA lab, leaving other labs alone |
| `sudo clab deploy -t "$SEA_TOPO"` | Deploy only the SEA lab |
| `sudo clab redeploy -t "$SEA_TOPO"` | Destroy and redeploy only the SEA lab, reusing its lab directory |
| `sudo clab destroy --all --cleanup` | **Destructive reset:** remove all deployed labs and their generated directories/configuration artifacts |

**Do not use `--cleanup` for routine restarts of the primary lab.** It removes persisted lab configuration artifacts. Similarly, `redeploy --cleanup` or `deploy --reconfigure` can discard previously saved artifacts and restart with initial configuration. Only use these if you explicitly intend to reset the lab and have backed up the state.

## 5. Docker basics — just what you need for this lab

| Command | What it does |
|---|---|
| `sudo docker pull alpine:3.25` | Downloads a base image |
| `sudo docker image ls` | Lists images available locally |
| `sudo docker build -t netlab-host:1.1 .` | Builds an image from the Dockerfile in the current directory |
| `sudo docker run --rm alpine:3.25 cat /etc/os-release` | Creates a temporary container, runs a command, removes the container |
| `sudo docker ps` | Lists running containers |
| `sudo docker ps -a` | Includes stopped containers |
| `sudo docker exec -it NAME bash` | Opens an interactive shell inside a running container that has Bash |
| `sudo docker logs NAME` | Shows container output |
| `sudo docker inspect NAME` | Shows detailed container settings |
| `sudo docker stats --no-stream` | Shows container CPU and memory use |
| `sudo docker stop NAME` | Stops a standalone container |
| `sudo docker rm NAME` | Removes a stopped standalone container |
| `sudo docker image rm IMAGE:TAG` | Removes a specified image/tag when safe to do so |

Replace `NAME` with an actual container name. Containerlab manages the lifecycle of lab nodes: deploy/destroy the lab through containerlab rather than manually starting/stopping its individual nodes.

An **image** is the template; a **container** is a running instance of that template. You build one image, then containerlab launches as many hosts as you want from it.

`-t` on a build specifies an image tag; `-it` on exec provides an interactive terminal; `--rm` on run automatically removes the temporary container on exit; the final dot in the build command means "use this directory as the build context."

Try Alpine:

```bash
sudo docker pull alpine:3.25
sudo docker run --rm alpine:3.25 cat /etc/os-release
sudo docker run --rm -it alpine:3.25 sh
```

Inside the temporary Alpine container:

```sh
hostname
ip addr
exit
```

It exits and is removed automatically. Alpine uses the APK package manager rather than APT.

---

## 6. Create the reusable endpoint image

Use the image-building directory you already created: `~/docker_images/alpine_netlab/netlab-endpoints`. This keeps reusable Docker build files, archives and the standalone smoke test separate from both the new data center lab and the SEA production lab. If you already built the image in another working directory, it is still available on the same Docker daemon. Moving its build files does not require rebuilding the image just to change directories. Reuse your existing public key if appropriate; never copy the private key into the image.

```bash
mkdir -p ~/docker_images/alpine_netlab/netlab-endpoints/keys
cd ~/docker_images/alpine_netlab/netlab-endpoints
```

Your Ubuntu directory layout (relevant paths, with planned files shown):

```text
~/
├── docker_images/
│   ├── cEOS-lab-4.37.1F.tar.xz
│   ├── cEOS-lab-4.37.1F.tar.xz.md5sum
│   ├── (your other existing vendor archives and VM images; unchanged)
│   └── alpine_netlab/
│       └── netlab-endpoints/
│           ├── Dockerfile
│           ├── entrypoint.sh
│           ├── sshd_config
│           ├── .dockerignore
│           ├── keys/
│           │   └── lab.pub
│           └── smoke.clab.yml
└── containerlabs/
    ├── clab-via-remote/
    │   └── sea_datacenter.clab.yml       # existing production lab
    └── arista_dc_lab_vxlan_evpn/          # new development lab
        ├── alpine-topology.clab.yml  # confirmed lab filename
        └── observability/                # optional, created later
```

The existing image archives in `docker_images` are not changed by building Alpine. The local image tag `netlab-host:1.1` belongs to the Docker daemon, not the source-code directory: either lab can reference the same tag without duplicating the image. The smoke-test topology is kept next to the Dockerfile for independent image validation and is not the main data center topology.

### 6.1 Create an SSH key for the lab

The image will accept public-key authentication for a non-root user called `lab`. It will never contain your private key, and passwords and SSH root login will be disabled.

Create a dedicated Ed25519 key **only if it doesn't already exist**:

```bash
mkdir -p ~/.ssh
chmod 700 ~/.ssh
if [ ! -f "$HOME/.ssh/netlab_ed25519" ]; then
  ssh-keygen -t ed25519 -f "$HOME/.ssh/netlab_ed25519" -C "netlab"
fi
```

Choose a passphrase when prompted. You can instead use an existing key by changing the paths in the guide.

Copy only the public key into the Alpine image project's `keys` directory:

```bash
cp ~/.ssh/netlab_ed25519.pub ./keys/lab.pub
chmod 644 ./keys/lab.pub
```

### 6.2 Create the Dockerfile

Run this on Ubuntu from `~/docker_images/alpine_netlab/netlab-endpoints`:

```bash
cat > Dockerfile <<'DOCKERFILE'
FROM alpine:3.25

RUN apk upgrade --no-cache \
    && apk add --no-cache \
        bash openssh iproute2 iputils iperf3 \
        curl wget bind-tools tcpdump \
        mtr ethtool netcat-openbsd python3 socat lldpd \
    && adduser -D -s /bin/bash lab

COPY sshd_config /etc/ssh/sshd_config
COPY entrypoint.sh /usr/local/bin/netlab-entrypoint
RUN chmod 0755 /usr/local/bin/netlab-entrypoint

EXPOSE 22

ENTRYPOINT ["/usr/local/bin/netlab-entrypoint"]
DOCKERFILE
```

Alpine 3.25 is a stable branch as of the date of this guide. Check its [release support schedule](https://www.alpinelinux.org/releases/) when updating the image. If you choose a different supported branch, review its package availability.

Alpine's BusyBox also provides a basic traceroute (run `busybox traceroute DESTINATION` if needed). Python is included so you can run `python3 -m http.server` and your own scripts. It increases the image's disk footprint, but it does not consume process memory when it isn't running. The same holds for the other command-line tools. No GUI or unnecessary web daemon is installed. The [Alpine lldpd package](https://pkgs.alpinelinux.org/package/v3.25/community/x86_64/lldpd) provides `lldpd`, `lldpcli`, and `lldpctl`. It is in Alpine's matching stable community repository; if APK cannot find it, inspect `/etc/apk/repositories` inside the build environment and confirm the same stable branch's community repository is enabled. Do not mix edge packages with stable. LLDP is a lightweight Layer 2 discovery process and is independent of SSH, IP addressing and EVPN.

### 6.3 Create the SSH server configuration

```bash
cat > sshd_config <<'SSHD'
Port 22
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitEmptyPasswords no
PermitRootLogin no
AuthorizedKeysFile .ssh/authorized_keys
AllowUsers lab
Subsystem sftp internal-sftp
SSHD
```

`EXPOSE 22` in the Dockerfile is descriptive; it does not publish the port to the Ubuntu server's public interfaces. Containerlab will provide the management network.

### 6.4 Create the startup script

Generate distinct SSH host keys when each container starts, then launch SSH as the foreground process. The mounted public key is copied into the lab user's home directory with the correct ownership and permissions.

```bash
cat > entrypoint.sh <<'SCRIPT'
#!/bin/sh
set -eu

KEYFILE=/run/netlab/lab.pub

if [ ! -s "$KEYFILE" ]; then
    echo "Missing public key: mount lab.pub at $KEYFILE" >&2
    exit 1
fi

# Ensure the non-root account is not locked. This randomly generated
# password is never disclosed; SSH password authentication is disabled.
printf 'lab:%s\n' "$(head -c 32 /dev/urandom | base64)" | chpasswd

mkdir -p /home/lab/.ssh /run/sshd
cp "$KEYFILE" /home/lab/.ssh/authorized_keys
chown -R lab:lab /home/lab/.ssh
chmod 700 /home/lab/.ssh
chmod 600 /home/lab/.ssh/authorized_keys

# Generate server keys only if they do not already exist.
ssh-keygen -A

# Validate the server configuration before starting.
# Start LLDP later via the topology exec commands, after the data links exist.
sshd -t
exec /usr/sbin/sshd -D -e
SCRIPT
```

### 6.5 Exclude unnecessary files from Docker builds

```bash
cat > .dockerignore <<'IGNORE'
*
!Dockerfile
!sshd_config
!entrypoint.sh
IGNORE
```

This avoids including your topology, public key, or any other files in the build context. Private keys must never be copied into an image.

### 6.6 Build and inspect the image

```bash
sudo docker build --pull -t netlab-host:1.1 .
sudo docker image ls netlab-host
```

The first build downloads Alpine and the packages. Later builds can reuse cached layers. The image is local to this Docker daemon; no registry or Docker Compose project is required. Use the new 1.1 tag so the original 1.0 image remains available for rollback. Building or tagging an image does **not** change running containers. If an older Dockerfile exists, save a copy before editing it, then add `lldpd` to its existing package list; the SSH files do not need to be recreated.

Check that the tools are installed without a running lab:

```bash
sudo docker run --rm --entrypoint /bin/sh netlab-host:1.1 -c '
cat /etc/os-release
iperf3 --version
python3 --version
ip -V
ssh -V
tcpdump --version
lldpd -v
lldpcli -v
apk info -e lldpd
'
```

Normally the image starts its SSH entrypoint; `--entrypoint /bin/sh` overrides it for this one-off package check. This verifies LLDP is installed, not that advertisements are being sent. Keep SSH as the foreground process. The LLDP daemon is started by containerlab `exec` after fabric links are created, not by OpenRC, systemd, or the SSH entrypoint. `lldpd` without `-d` daemonizes and returns, so containerlab can finish executing the startup list.

---

## 7. Smoke test using two Linux containers (no switches)

Before modifying an EVPN topology, deploy a disposable test lab containing two endpoints connected directly to each other. This validates the Docker image, SSH, LLDP, application tools, containerlab interface creation, and addressing independently of EOS.

Create the topology:

```bash
cd ~/docker_images/alpine_netlab/netlab-endpoints

cat > smoke.clab.yml <<'YAML'
name: host-smoke

topology:
  kinds:
    linux:
      image: netlab-host:1.1
      binds:
        - ./keys/lab.pub:/run/netlab/lab.pub:ro

  nodes:
    h1:
      kind: linux
      exec:
        - ip link set eth1 up
        - ip addr replace 192.0.2.11/24 dev eth1
        - lldpd -I eth1

    h2:
      kind: linux
      exec:
        - ip link set eth1 up
        - ip addr replace 192.0.2.12/24 dev eth1
        - lldpd -I eth1

  links:
    - endpoints: ["h1:eth1", "h2:eth1"]
YAML

sudo containerlab deploy -t smoke.clab.yml
sudo containerlab inspect -t smoke.clab.yml
```

The test uses the documentation subnet 192.0.2.0/24. Check it doesn't overlap any connected network in your lab.

Your container names should be `clab-host-smoke-h1` and `clab-host-smoke-h2`. The inspect command displays the actual names and management IP addresses.

### 7.1 Discover the two types of interfaces

```bash
sudo docker exec clab-host-smoke-h1 ip -br addr
sudo docker exec clab-host-smoke-h1 ip route
```

- `eth0`: Docker/containerlab management interface. Normally it has a management IP address and the ordinary default route.
- `eth1`: directly wired test/fabric data interface.

Test the directly attached connection:

```bash
sudo docker exec clab-host-smoke-h1 ping -c 4 192.0.2.12
sudo docker exec clab-host-smoke-h2 ping -c 4 192.0.2.11
```

### 7.1.1 Verify LLDP in the smoke test

Wait about 30 seconds for advertisements, then query both hosts from Ubuntu:

```bash
sudo docker exec clab-host-smoke-h1 lldpcli show neighbors
sudo docker exec clab-host-smoke-h2 lldpctl
```

Each host should discover the other via eth1. The `-I eth1` startup argument prevents advertisements on eth0; the management path is reserved for SSH and Docker/containerlab access. The neighbor name may be the container's configured hostname rather than the short topology node name. If one side is absent, check `sudo docker exec clab-host-smoke-h1 lldpcli show interfaces` and Section 8.4.4.

### 7.2 SSH from Ubuntu to each host

Containerlab normally makes its container names resolvable on the lab server:

```bash
ssh -i ~/.ssh/netlab_ed25519 -o IdentitiesOnly=yes lab@clab-host-smoke-h1
```

On the first connection, verify the SSH server fingerprint before accepting it. You can obtain the actual fingerprint using:

```bash
sudo docker exec clab-host-smoke-h1 ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

If the name is not resolvable, use the management IP displayed by `containerlab inspect`. Inside the SSH session:

```bash
whoami
hostname
ip -br addr
ping -c 4 192.0.2.12
exit
```

You can also use an SSH session from your Mac to the Ubuntu server and then connect to these lab hosts from Ubuntu. You do not need to expose all endpoint SSH services to the LAN or Internet.

For unrestricted troubleshooting inside the container, `docker exec` is simpler than SSH and defaults to root in this image:

```bash
sudo docker exec -it clab-host-smoke-h1 bash
exit
```

The `lab` SSH account is an ordinary user, so tasks such as changing routes, addresses, or packet captures may require root via Docker exec.

### 7.3 Test iPerf3

Use two Ubuntu terminal sessions (or two SSH sessions to Ubuntu).

Terminal 1 — run the server on h2:

```bash
sudo docker exec -it clab-host-smoke-h2 iperf3 -s -B 192.0.2.12
```

Terminal 2 — run the client:

```bash
sudo docker exec clab-host-smoke-h1 iperf3 -c 192.0.2.12 -B 192.0.2.11 -t 10
```

Use Ctrl+C in Terminal 1 when done. Both endpoints use the test interfaces rather than the shared management network.

### 7.4 Test HTTP

Terminal 1 — start an HTTP server on h2:

```bash
sudo docker exec -it clab-host-smoke-h2 sh -c 'mkdir -p /tmp/www && echo Hello-from-h2 >/tmp/www/index.html && exec python3 -m http.server 8080 --bind 192.0.2.12 --directory /tmp/www'
```

Terminal 2 — fetch the page from h1:

```bash
sudo docker exec clab-host-smoke-h1 curl -fsS --interface 192.0.2.11 http://192.0.2.12:8080/
```

Expected result: `Hello-from-h2`. Ctrl+C stops the server.

### 7.5 Measure idle memory

Once application servers have been stopped:

```bash
sudo docker stats --no-stream clab-host-smoke-h1 clab-host-smoke-h2
free -h
sudo docker image ls netlab-host
```

Docker stats reports memory used by each running container; image size reports on-disk image storage, not RAM. Record actual values from your server instead of assuming a fixed memory limit or footprint.

### 7.6 Remove the smoke test lab

```bash
sudo containerlab destroy -t smoke.clab.yml
```

This deletes the smoke test containers and their ephemeral filesystem changes while preserving the reusable host image and source files.

---

## 8. Add the hosts to your new Arista VXLAN/EVPN lab

The new topology is `alpine-topology.clab.yml` with top-level `name: alpine-topology`. The original planned directory is `~/containerlabs/arista_dc_lab_vxlan_evpn`. Your latest prompt was in `~/docker_images/alpine_netlab/netlab-endpoints/alpine-topology`; use the directory that actually contains the running topology and its generated `clab-alpine-topology` directory. For a **new** lab only, create the planned directory if necessary:

```bash
mkdir -p ~/containerlabs/arista_dc_lab_vxlan_evpn
cd ~/containerlabs/arista_dc_lab_vxlan_evpn
```

The examples match the current `alpine-topology` file with nodes leaf1, leaf2, host1–host4 and mlag-host. Confirm interface assignments and addresses if you change the topology. Merge snippets into its complete topology; do not overwrite the existing SEA production topology. This guide provides endpoint integration, not a complete spine/leaf configuration.

### Example addressing plan

| Host | Leaf | Switch port | VLAN | L2 VNI | IP address | Gateway |
|---|---|---|---:|---:|---|---|
| host1 | leaf1 | Ethernet1 | 10 | 10010 | 10.10.10.11/24 | 10.10.10.1 |
| host2 | leaf1 | Ethernet2 | 20 | 10020 | 10.10.20.11/24 | 10.10.20.1 |
| host3 | leaf2 | Ethernet1 | 10 | 10010 | 10.10.10.12/24 | 10.10.10.1 |
| host4 | leaf2 | Ethernet2 | 20 | 10020 | 10.10.20.12/24 | 10.10.20.1 |

Use the same VLAN/VNI on both leaves. The per-VLAN gateway addresses match the anycast/distributed gateway design. Since these two leaves form one MLAG VTEP, traffic between them can cross the peer link without VXLAN encapsulation; add an independent VTEP to test remote VXLAN forwarding. The separately prepared underlay and overlay configuration guides provide the matching EOS configurations.

The switch interfaces listed here must be **unused access ports**. If Ethernet1 and Ethernet2 are already your spine uplinks, choose other available ports (e.g., Ethernet3 and Ethernet4), and change the YAML and EOS interface configuration to match.

### 8.1 Merge the following sections into your existing topology

Under your existing `topology.kinds`, add (or merge with the existing `linux` settings):

```yaml
linux:
  image: netlab-host:1.1
  binds:
    - ~/docker_images/alpine_netlab/netlab-endpoints/keys/lab.pub:/run/netlab/lab.pub:ro
```

The bind mount deliberately uses the absolute Ubuntu path to your public key, since the reusable image directory is separate from the new topology. It also works from your SEA topology if you later add Alpine hosts there. The smoke test in Section 7 retains the shorter relative `./keys/lab.pub` path because it lives alongside the key directory. If you already use Linux nodes with other images, set these options under the specific host nodes instead of changing the existing kind defaults.

Under `topology.nodes`, preserve your existing switch declarations and add:

```yaml
host1:
  kind: linux
  exec:
    - ip link set eth1 up
    - ip addr replace 10.10.10.11/24 dev eth1
    - ip route replace 10.10.20.0/24 via 10.10.10.1 dev eth1
    - lldpd -I eth1

host2:
  kind: linux
  exec:
    - ip link set eth1 up
    - ip addr replace 10.10.20.11/24 dev eth1
    - ip route replace 10.10.10.0/24 via 10.10.20.1 dev eth1
    - lldpd -I eth1

host3:
  kind: linux
  exec:
    - ip link set eth1 up
    - ip addr replace 10.10.10.12/24 dev eth1
    - ip route replace 10.10.20.0/24 via 10.10.10.1 dev eth1
    - lldpd -I eth1

host4:
  kind: linux
  exec:
    - ip link set eth1 up
    - ip addr replace 10.10.20.12/24 dev eth1
    - ip route replace 10.10.10.0/24 via 10.10.20.1 dev eth1
    - lldpd -I eth1
```

Append to the existing `topology.links` list (adjust switch port numbers):

```yaml
- endpoints: ["leaf1:eth1", "host1:eth1"]
- endpoints: ["leaf1:eth2", "host2:eth1"]
- endpoints: ["leaf2:eth1", "host3:eth1"]
- endpoints: ["leaf2:eth2", "host4:eth1"]
```

Do not duplicate the top-level `topology`, `kinds`, `nodes`, or `links` keys when merging YAML. Preserving the existing node `exec` commands, append `lldpd -I eth1` after each host's address and routing commands. Run only one LLDP daemon per container. Section 8.4 explains how to update the original `netlab-host:1.0` lab with this new image and startup configuration.

**Why not replace the default route?** Docker/containerlab's `eth0` management network retains its default route, allowing you to access hosts over SSH from the Ubuntu server. The explicit `eth1` routes force the test subnets through your VXLAN/EVPN fabric. Add more specific fabric routes as your topology grows. Avoid overlapping address space between the management and fabric networks.

### 8.2 Configure the matching leaf access ports

For the example port allocation, each leaf needs the following basic interface assignments (adapt to your existing EOS config):

```text
vlan 10
vlan 20
!
interface Ethernet1
   switchport
   switchport mode access
   switchport access vlan 10
   no shutdown
!
interface Ethernet2
   switchport
   switchport mode access
   switchport access vlan 20
   no shutdown
```

These commands assume appropriate EOS switchport support/configuration. They are **not** a complete VXLAN EVPN fabric configuration. Your fabric also requires an underlay, EVPN BGP sessions, VTEP reachability, VLAN-to-VNI mappings, and, for inter-VLAN routing, valid SVIs/gateways and the correct VRF/L3VNI/IRB configuration for your design.

### 8.3 Deploy or redeploy the new topology deliberately

From the directory containing your actual running topology (see Section 8 and check with `pwd`):

```bash
find . -maxdepth 1 -type f -name '*.clab.yml'
```

Set `TOPO` to the actual new topology filename. Do not use `SEA_TOPO` for these development tests.

```bash
TOPO="$(realpath alpine-topology.clab.yml)"
ls -l "$TOPO"
sudo containerlab inspect -t "$TOPO"
```

If the lab is already running, save the EOS configurations and back up your topology and startup configs first. Adding nodes and links to an existing deployed lab usually requires redeploying the topology. Plan for disruption; for a deterministic cold redeploy, destroy and deploy the lab once ready:

```bash
sudo containerlab destroy -t "$TOPO"
sudo containerlab deploy -t "$TOPO"
sudo containerlab inspect -t "$TOPO"
```

If the lab isn't running yet, simply deploy. Avoid `destroy --cleanup` unless you intentionally want to delete the lab directory and any persisted data there. Do not start or restart individual cEOS or Linux lab containers using Docker as a substitute for containerlab deployment. These targeted commands do not disturb the existing SEA production lab; verify that you have sufficient memory before running both labs concurrently. When you next intentionally clear all labs, follow Section 4.3 and automatically redeploy only SEA.

### 8.4 Enable LLDP in your existing alpine-topology lab

#### 8.4.1 Why the hosts were missing from EOS LLDP neighbors

On leaf2, `show lldp neighbors` displayed spine1 on Ethernet3, spine2 on Ethernet4, leaf1 on Ethernet6/7, and other cEOS neighbors on Ma0. It did not display host3, host4 or mlag-host. This was expected with the original Alpine image: LLDP is not an automatic consequence of a Linux interface being up, an IP address, LACP, or traffic forwarding. The host must actively send LLDP advertisements, and the receiving switch port must have LLDP reception enabled. The original `netlab-host:1.0` Dockerfile lacked `lldpd`. A cEOS switch already runs LLDP, while an Alpine endpoint needs the daemon.

#### 8.4.2 Quick fix without restarting the running lab

If you want LLDP immediately, run these commands on Ubuntu. They install LLDP only in the five running Alpine containers, never on the Ubuntu host or on the SEA lab. If LLDP was already started on a host, the commands reconfigure the existing daemon's interface selection rather than start a second daemon.

```bash
LAB=alpine-topology
for host in host1 host2 host3 host4; do
    c="clab-$LAB-$host"
    sudo docker exec "$c" apk add --no-cache lldpd &&
    sudo docker exec "$c" sh -c 'if pidof lldpd >/dev/null; then
        lldpcli configure system interface pattern eth1
    else
        lldpd -I eth1
    fi' || break
done

c="clab-$LAB-mlag-host"
sudo docker exec "$c" apk add --no-cache lldpd &&
sudo docker exec "$c" sh -c 'if pidof lldpd >/dev/null; then
    lldpcli configure system interface pattern eth1,eth2
else
    lldpd -I eth1,eth2
fi'
```

For the dual-homed host, advertise on the physical bond members `eth1,eth2`, not on `bond0` or management eth0. LLDP discovers each physical neighbor, while LACP controls aggregation. Allow for discovery time and verify both links; exact port identifiers and bond-member advertisement behavior can vary by kernel and daemon version. If the package cannot be downloaded, check DNS/outbound access from the container's management network and its Alpine repositories.

This fixes discovery in the current containers, but does **not** update the locally built image. The installed package and runtime settings will be lost when these containers are removed. No EOS config or Ubuntu networking change is required.

#### 8.4.3 Permanent update — build, smoke-test, save and redeploy

1. Update your Dockerfile as in Section 6.2, adding `lldpd` to the package list. Leave your existing `entrypoint.sh`, SSH keys and SSH configuration in place.
2. Build a **new versioned image**, retaining the existing 1.0 image:

   ```bash
   cd ~/docker_images/alpine_netlab/netlab-endpoints
   sudo docker build --pull -t netlab-host:1.1 .
   sudo docker image ls netlab-host
   sudo docker run --rm --entrypoint /bin/sh netlab-host:1.1 -c 'lldpd -v && lldpcli -v'
   ```

3. Update the smoke topology to reference `netlab-host:1.1` and start LLDP on eth1 (Section 7). Deploy/test/destroy **only** the smoke lab.
4. Locate the live development topology before editing or performing any deployment:

   ```bash
   find "$HOME/containerlabs" "$HOME/docker_images/alpine_netlab/netlab-endpoints"        -type f -name alpine-topology.clab.yml -print 2>/dev/null
   sudo containerlab inspect --all
   ```

   In the directory that contains the correct topology and its existing lab artifacts (your latest prompt was under `~/docker_images/alpine_netlab/netlab-endpoints/alpine-topology`), run:

   ```bash
   TOPO="$(realpath alpine-topology.clab.yml)"
   ls -l "$TOPO"
   grep '^name:' "$TOPO"
   sudo containerlab inspect -t "$TOPO"
   ```

   Verify you see `name: alpine-topology` and the expected nine nodes. If more than one candidate topology exists, choose the one for the running lab; do not guess or overwrite the SEA topology.
5. Save and back up the cEOS configuration **before changing the topology**. The cEOS kind normally persists each node's startup configuration at `clab-alpine-topology/<node>/flash/startup-config`, adjacent to the topology. Check the save result and verify all four files exist and contain the configured underlay/overlay (when applied).

   ```bash
   sudo containerlab save -t "$TOPO"

   LAB_ARTIFACTS="$(dirname "$TOPO")/clab-alpine-topology"
   for n in spine1 spine2 leaf1 leaf2; do
       sudo ls -l "$LAB_ARTIFACTS/$n/flash/startup-config"
   done
   ```

   Stop if a save failed or the expected configuration files are missing. If containerlab has a custom lab directory, locate the actual startup configs instead (inspect container mounts if needed). Copy the topology and generated lab artifacts to a protected backup directory; they may contain credentials and keys.

   ```bash
   BACKUP="$HOME/containerlabs/alpine-backups/$(date +%Y%m%d-%H%M%S)"
   (umask 077; mkdir -p "$BACKUP")
   sudo cp -a "$TOPO" "$LAB_ARTIFACTS" "$BACKUP/"
   sudo chmod 700 "$BACKUP"
   sudo ls -l "$BACKUP"
   ```

6. Edit the **actual** `alpine-topology.clab.yml` (e.g., `nano "$TOPO"`). In the Linux kind, replace `image: netlab-host:1.0` with `image: netlab-host:1.1`. Update any individual Linux nodes that override the image tag, including mlag-host if it has a node-level image field. Keep the cEOS image and all links and existing exec entries unchanged.

   Add `- lldpd -I eth1` as the **last** exec entry on host1, host2, host3 and host4, and `- lldpd -I eth1,eth2` as the last exec entry on mlag-host (after configuring the bond). Sections 8.1 and 9.4 show the complete node snippets. Do not add a second exec key.
7. Review your changes, then deliberately redeploy the development lab only when you are ready for a planned outage; cEOS and MLAG convergence may take several minutes.

   ```bash
   grep -nE 'name:|image:|lldpd' "$TOPO"
   sudo containerlab redeploy -t "$TOPO"
   sudo containerlab inspect -t "$TOPO"
   ```

   Use the ordinary redeploy (no `--cleanup`, no `--reconfigure`, no destroy-all). The existing persisted cEOS configs should be reused. If your version lacks redeploy, use targeted `destroy -t "$TOPO"` followed by `deploy -t "$TOPO"` without cleanup, after verifying your backup. On newer versions, an ordinary deploy may support updating just the affected nodes; check your installed version's capabilities before relying on that. The new version of the image and topology startup commands are both required. Never assume editing the Dockerfile, rebuilding an image, or restarting a single Docker container will rewire the entire lab correctly.

8. Confirm the new image and the saved switch configuration, then verify LLDP as below and re-run the traffic and MLAG checks. Rebuilding/recreating the Alpine hosts also regenerates their SSH host keys; verify the new fingerprints if SSH warns.

   ```bash
   sudo docker inspect clab-alpine-topology-host3 --format '{{.Config.Image}}'
   sudo docker exec clab-alpine-topology-host3 apk info -e lldpd
   ```

   Expected image: `netlab-host:1.1`. If rollback is needed, restore the saved topology with its original 1.0 image and old exec entries, and use the saved cEOS startup configs; redeploy only this lab with the original artifacts. Do not remove the old image until the new version is proven.

#### 8.4.4 Verify and troubleshoot LLDP

After roughly 30 seconds, on the actual EOS switch CLI:

```bash
sudo docker exec -it clab-alpine-topology-leaf2 Cli
```

```text
enable
show interfaces status
show lldp neighbors
show lldp neighbors detail
```

Expected **host-facing** entries (in addition to the existing cEOS neighbors):

| Leaf | EOS physical interface | Endpoint | Alpine interface |
|---|---|---|---|
| leaf1 | Ethernet1 | host1 | eth1 |
| leaf1 | Ethernet2 | host2 | eth1 |
| leaf1 | Ethernet5 | mlag-host | eth1 |
| leaf2 | Ethernet1 | host3 | eth1 |
| leaf2 | Ethernet2 | host4 | eth1 |
| leaf2 | Ethernet5 | mlag-host | eth2 |

Depending on the EOS/LLDP implementation, port IDs can appear as names, MAC addresses or other identifiers, and LAG entries may be represented differently. The two MLAG host connections should be identifiable on the two separate switches. Do not expect ordinary LLDP to discover remote devices across a VXLAN tunnel; it is direct-link discovery.

From the Alpine side (on Ubuntu):

```bash
sudo docker exec clab-alpine-topology-host3 lldpcli show neighbors
sudo docker exec clab-alpine-topology-host3 lldpcli show interfaces
sudo docker exec clab-alpine-topology-mlag-host lldpcli show neighbors
sudo docker exec clab-alpine-topology-mlag-host cat /proc/net/bonding/bond0
```

If a neighbor does not appear:

- Check `sudo docker exec clab-alpine-topology-host3 ip -br link`, `apk info -e lldpd` and `pidof lldpd` in that container. Confirm the data link exists, is up, and the daemon is active.
- Inspect the daemon's interface list using `lldpcli show interfaces`. Check that the intended data interface(s) are selected and eth0 is not selected.
- Check EOS `show lldp local-info`, `show lldp neighbors detail` and the physical port state. Make sure LLDP is enabled globally and is not disabled on the relevant switch port. If LLDP is explicitly disabled, review the current config and enable it using EOS `lldp run` globally and `lldp receive` / `lldp transmit` on the relevant port as needed. Do not enable LLDP on unrelated ports merely for this test.
- Capture LLDP frames directly on the Alpine data interface while allowing up to a minute for advertisements:

  ```bash
  sudo docker exec -it clab-alpine-topology-host3 tcpdump -ni eth1 -e 'ether proto 0x88cc'
  ```

  Stop with Ctrl+C. For the bonded endpoint capture eth1 and eth2 separately and verify the upstream LACP/MLAG state. Even if LLDP is absent, a working link can still forward ordinary traffic; use ping, ARP, the switch MAC table and bond status to check forwarding independently.

- If you're measuring or documenting the topology with SuzieQ or another LLDP-aware tool, enabling advertisements on these Alpine interfaces makes the endpoint links visible to discovery. Management LLDP is intentionally excluded on the Alpine hosts.

Official references: [lldpd usage and interface selection](https://lldpd.github.io/usage.html), [Alpine v3.25 LLDP package](https://pkgs.alpinelinux.org/package/v3.25/community/x86_64/lldpd), [containerlab node exec](https://containerlab.dev/manual/nodes/), [containerlab cEOS configuration persistence](https://containerlab.dev/manual/kinds/ceos/), [Arista EOS LLDP](https://www.arista.com/en/um-eos/eos-link-layer-discovery-protocol).

---

## 9. Dual-home Alpine hosts to a cEOS MLAG pair (LACP or static EtherChannel)

You can use the **same netlab-host image** from Section 6 for single-homed, dual-homed, and VLAN-tagged endpoints. Docker containers share Ubuntu's Linux kernel, which provides the native Ethernet bonding driver. The Alpine image already includes `iproute2` and `ethtool`; no additional image or cEOS host is needed.

Your Ubuntu server has reported kernel `5.15.0-191-generic` on x86_64. The Linux 5.15 bonding driver supports the modes below; confirm that this specific installed kernel has the driver available and that the lab's container runtime permits creating virtual bond interfaces.

| Linux bond mode | Number | Matching upstream EOS setup | When to use |
|---|---:|---|---|
| `802.3ad` | 4 | `channel-group 10 mode active` (LACP) | **Recommended for MLAG**; negotiated active links, hashing and failover |
| `balance-xor` | 2 | `channel-group 10 mode on` | Static EtherChannel, for specific lab tests |
| `active-backup` | 1 | Independently configured compatible access ports, not one EtherChannel | One active member, one standby |
| `balance-rr` | 0 | Static EtherChannel | Round-robin transmission; can cause packet reordering |

IEEE 802.3ad link aggregation is now standardized as IEEE 802.1AX, although Linux continues to identify its LACP mode as `802.3ad`.

### 9.1 Check the Ubuntu server: is bonding already set up?

There are three separate questions:

1. Is a physical/server-side bond already configured on Ubuntu to upstream physical switches?
2. Does the running Linux kernel support the bonding driver?
3. Can Docker create a new independent bond inside an Alpine container's network namespace?

**You do not need to configure a physical EtherChannel on the Ubuntu server to use LACP inside containerlab.** The lab hosts have their own virtual Ethernet links and network namespaces. Do not modify the Ubuntu NICs, default route, or management interface; doing so could disconnect your SSH session.

#### Check A — inspect Ubuntu's currently configured bonds (read-only)

Run these commands in your regular Ubuntu shell, **not** inside an Alpine container:

```bash
hostname
uname -r
ip -br link
ip -br addr
ip route show default
ip -d link show type bond
```

Then check the bonding driver's runtime information:

```bash
if [ -d /proc/net/bonding ]; then
  ls -l /proc/net/bonding
  for bond in /proc/net/bonding/*; do
    [ -f "$bond" ] || continue
    echo "===== $bond ====="
    cat "$bond"
  done
else
  echo "No /proc/net/bonding directory in the server network namespace."
fi
```

Optional read-only checks of persistent network configuration, depending on your server's management tools:

```bash
# Inspect Ubuntu Netplan's merged bond configuration (if available).
if command -v netplan >/dev/null 2>&1; then
  sudo netplan get network.bonds
fi

# Inspect NetworkManager's connections if it is installed.
if command -v nmcli >/dev/null 2>&1; then
  nmcli connection show
  nmcli device status
fi

# Inspect systemd-networkd devices if networkctl is available.
if command -v networkctl >/dev/null 2>&1; then
  networkctl list
fi
```

Netplan may report a missing `network.bonds` key if no bonds are configured. Runtime checks are authoritative about current interface state; persistent configuration may contain bonds that have not yet been applied. Other configurations (e.g., systemd-networkd or NetworkManager) can also create bonds outside Netplan. Review results locally and redact sensitive configuration before sharing.

| What you see | Meaning |
|---|---|
| A bond such as `bond0` in `ip -d link show type bond` | A bond exists in the Ubuntu server namespace |
| `Bonding Mode: IEEE 802.3ad Dynamic link aggregation` | The server's existing bond is configured for LACP |
| `Bonding Mode: load balancing (xor)` | The bond uses static/hash-based aggregation |
| `Bonding Mode: fault-tolerance (active-backup)` | Server has active/standby bonding, not LACP |
| `Slave Interface` lines and both links up | Details of existing member interfaces; verify partner/aggregator state for LACP |
| No bond interfaces or files in `/proc/net/bonding` | No current bond in this namespace, or the bonding driver has not been initialized; **this does not mean the kernel lacks bonding support** |

An Ubuntu bridge such as `docker0`, a Linux bridge, or a Docker `veth` interface is not a Linux bond.

#### Check B — verify kernel bonding support

```bash
grep '^CONFIG_BONDING=' "/boot/config-$(uname -r)" 2>/dev/null || true
lsmod | grep '^bonding ' || true
modinfo bonding 2>/dev/null | head -20
test -d /sys/module/bonding && echo "Bonding driver is present in sysfs"
```

| Result | Interpretation |
|---|---|
| `CONFIG_BONDING=m` | Bonding is built as a loadable kernel module |
| `CONFIG_BONDING=y` | Bonding is compiled into the kernel; it need not appear in `lsmod` |
| `lsmod` shows `bonding` | Module is already loaded |
| `modinfo bonding` reports module information | The corresponding module is available for this kernel |
| `modinfo` finds nothing and no built-in support is shown | Investigate kernel/module packaging before proceeding; this alone is not conclusive |
 
If the module is available but not loaded, and no existing configuration requires other parameters, load it without requesting a default server-side bond:

```bash
sudo modprobe bonding max_bonds=0
lsmod | grep '^bonding ' || true
```

`max_bonds=0` on initial module loading avoids pre-creating a default bond in the host namespace. It does not prevent us from explicitly creating bonds. If the driver is already loaded or built-in, do not try to unload or reconfigure it. Never use `rmmod bonding` on a remotely managed Ubuntu server; existing network interfaces can depend on it.

If loading fails because the module file is missing, identify your kernel package and check availability of matching modules (do not blindly install or change kernels):

```bash
uname -r
apt-cache policy "linux-modules-$(uname -r)" "linux-modules-extra-$(uname -r)"
sudo modprobe -n -v bonding
```

If the system already has a managed bond, leave its configuration alone. If this is a lab server with no existing bonding module configuration, and you want the driver preloaded on reboot, first inspect existing options:

```bash
modprobe -c | grep '^options bonding ' || true
grep -Rns '^[[:space:]]*bonding[[:space:]]*$' /etc/modules-load.d /usr/lib/modules-load.d 2>/dev/null || true
```

Only if you confirm there is no conflicting bonding setup, you can optionally create dedicated files with the following settings:

```bash
echo 'options bonding max_bonds=0' | sudo tee /etc/modprobe.d/netlab-bonding.conf
echo bonding | sudo tee /etc/modules-load.d/netlab-bonding.conf
```

This is optional. Loading on demand is enough; do not override an existing host networking policy, edit Netplan, apply Netplan, or reboot just to configure endpoint bonding.

#### Check C — prove the server kernel can create an LACP bond safely

Use a temporary Linux network namespace, not the server's management network. This creates a virtual bond with no members and no IP address, displays it, then removes the entire test namespace.

```bash
NS="clab-bond-check-$$"
sudo ip netns add "$NS" && (
  set -e
  trap 'sudo ip netns del "$NS"' EXIT
  sudo ip -n "$NS" link add bond-test type bond mode 802.3ad miimon 100 lacp_rate fast
  sudo ip -n "$NS" -d link show bond-test
  sudo ip netns exec "$NS" cat /proc/net/bonding/bond-test
)
```

Expected: the output identifies the interface as a bond with the IEEE 802.3ad mode. With no member links or partner switch, the bond does not negotiate LACP or pass traffic; that's intentional. Failure may indicate missing bonding support or restricted namespace permissions. The test does not change existing Ubuntu interface IPs or routes.

#### Check D — prove Docker can create a bond in your actual Alpine image

After building `netlab-host:1.1` in Section 6:

```bash
sudo docker run --rm --network none --cap-add NET_ADMIN \
  --entrypoint /bin/sh netlab-host:1.1 -c '
    set -e
    ip link add bond-test type bond mode 802.3ad miimon 100 lacp_rate fast xmit_hash_policy layer2+3
    ip -d link show bond-test
    cat /proc/net/bonding/bond-test
    ip link del bond-test
  '
```

This runs a disposable container with no external network, overrides the SSH entrypoint, and provides the capability needed to create virtual interfaces. The temporary container and its bond disappear at exit. If it succeeds, no kernel or image changes are needed for basic LACP endpoint configuration.

Containerlab normally runs nodes in privileged mode, so `NET_ADMIN` is ordinarily already available. If your Linux node is intentionally configured with `privileged: false`, explicitly grant the narrower `cap-add: [NET_ADMIN]` permission for bond creation; other tools such as packet capture can have separate capability requirements. Do not change the privileges of the Ubuntu daemon or make the Docker socket accessible to everyone.

### 9.2 Example dual-homed topology

```text
                  MLAG peer-link
          +-----------------------------+
          |                             |
      +-------+                     +-------+
      | Leaf1 |                     | Leaf2 |
      +-------+                     +-------+
         Et5                           Et5
          |                             |
         eth1                          eth2
          |                             |
          +----------- bond0 -----------+
                    mlag-host
                 10.10.10.21/24

   eth0 remains separate for containerlab management/SSH.
   Port-Channel10 / MLAG ID 10 / access VLAN 10
```

This is an **additional host** for the topology from Section 8, not a replacement for existing host1 through host4. Assume `leaf1` and `leaf2` are configured as a healthy MLAG pair and Ethernet5 is free on both switches. Choose other available ports if needed. The endpoint's fabric IP is `10.10.10.21/24`, distinct from the other example addresses.

### 9.3 Configure the upstream Arista cEOS MLAG port-channel

On **both leaves**, using their respective Ethernet5 access ports, configure the same port-channel and MLAG ID:

```text
vlan 10
!
interface Ethernet5
   description Alpine dual-homed test endpoint
   channel-group 10 mode active
   no shutdown
!
interface Port-Channel10
   description Alpine mlag-host
   switchport
   switchport mode access
   switchport access vlan 10
   mlag 10
   no shutdown
```

This assumes that the appropriate VLAN and MLAG domain, peer-link, local interface and peer address, VLAN-to-VNI mapping, and, if needed, distributed gateway are already configured. It does not build an MLAG domain from scratch. Verify existing MLAG health and consistency before using the host.

```text
show mlag
show mlag interfaces
show port-channel summary
show lacp neighbor
```

Use identical VLAN and compatible MTU settings on both peers. An active LACP peer can negotiate against an active or passive peer. Check that any minimum-link settings permit single-member operation if you want to demonstrate failover.

### 9.4 Add the LACP host to your existing containerlab topology

Under your existing `topology.nodes` section, add the following node. The image and public-key bind path match the guide's existing project layout:

```yaml
mlag-host:
  kind: linux
  image: netlab-host:1.1
  binds:
    - ~/docker_images/alpine_netlab/netlab-endpoints/keys/lab.pub:/run/netlab/lab.pub:ro
  exec:
    - ip link add bond0 type bond mode 802.3ad miimon 100 lacp_rate fast xmit_hash_policy layer2+3
    - ip link set eth1 down
    - ip link set eth2 down
    - ip link set eth1 master bond0
    - ip link set eth2 master bond0
    - ip link set eth1 up
    - ip link set eth2 up
    - ip link set bond0 up
    - ip addr replace 10.10.10.21/24 dev bond0
    - ip route replace 10.10.20.0/24 via 10.10.10.1 dev bond0
    - lldpd -I eth1,eth2
```

If you are inheriting the same public-key bind from `topology.kinds.linux` in Section 8, omit the node-level `binds` to avoid duplicates. The host-side source is intentionally absolute because the key resides under docker_images, not beside the topology.

Under the existing `topology.links` list, append:

```yaml
- endpoints: ["leaf1:eth5", "mlag-host:eth1"]
- endpoints: ["leaf2:eth5", "mlag-host:eth2"]
```

The IP address and fabric-specific routes belong to `bond0`, **not** to its individual member interfaces. Do not include `eth0` in the bond. The management network retains its existing default route for SSH. The final LLDP command starts discovery on the two underlying physical data links after bond creation, so each leaf can discover its directly connected host member. It does not send LLDP on eth0, and it does not change LACP or the address on bond0.

Key bonding parameters:

| Parameter | Purpose |
|---|---|
| `mode 802.3ad` | Negotiates LACP |
| `miimon 100` | Checks member link state every 100 milliseconds |
| `lacp_rate fast` | Requests frequent LACP PDUs (one second nominal interval) rather than the default slow periodic rate |
| `xmit_hash_policy layer2+3` | Hashes traffic using L2/L3 information; useful across multiple peers |

As with other topology changes, back up your EOS configs and topology before redeploying. See Section 8.3. The bond creation commands run during containerlab deployment, after the data links are available. Recreating the container recreates its logical interface; don't run the entire creation sequence blindly a second time inside a live node.

### 9.5 Verify the Alpine bond and the upstream MLAG

From Ubuntu, set the lab name to the actual top-level `name:` in your topology:

```bash
LAB=alpine-topology
MH="clab-${LAB}-mlag-host"
sudo containerlab inspect --all
sudo docker exec "$MH" ip -br addr
sudo docker exec "$MH" ip -d link show bond0
sudo docker exec "$MH" cat /proc/net/bonding/bond0
sudo docker exec "$MH" ip route get 10.10.10.12
sudo docker exec "$MH" ip route get 10.10.20.12
```

Expected bond state (exact kernel output varies):

- Bonding Mode: IEEE 802.3ad Dynamic link aggregation.
- Both eth1 and eth2 are listed as member/slave interfaces.
- Both report up; the active aggregator includes two ports.
- Both members reference the same active aggregator ID and compatible actor/partner keys.
- Both see the same logical MLAG partner system ID.
- LACP actor/partner state indicates synchronization, collecting and distributing; inspect the detailed state fields and EOS port-channel output rather than assuming link-up means aggregation succeeded.
- Same-subnet traffic uses `bond0`; traffic to VLAN 20 uses the example gateway via `bond0`.

On both leaves:

```text
show mlag
show mlag interfaces
show port-channel summary
show lacp neighbor
show interfaces Port-Channel10
```

Check that MLAG is healthy and the appropriate local physical interface is synchronized and bundled in Port-Channel10 on each peer. If the Linux bond has only one active aggregator member even when both veths are up, check the partner system IDs, LACP mode and compatibility, VLAN/MLAG ID, link speed/duplex, and switch MLAG peering.

If you need to look at the LACP packets themselves:

```bash
sudo docker exec -it "$MH" tcpdump -eni eth1 'ether proto 0x8809'
```

Repeat on eth2. EtherType 0x8809 is Slow Protocols, which includes LACP. Inspect the decoded packet to confirm it is LACP; a link-up indication alone is not proof of negotiation.

### 9.6 Test both application traffic and member failover

First check same-VLAN and cross-VLAN connectivity via the bond:

```bash
sudo docker exec "$MH" ping -c 4 -I bond0 10.10.10.12
sudo docker exec "$MH" ping -c 4 -I bond0 10.10.20.12
```

Use a truly remote VTEP endpoint if you want to prove traffic crosses a VXLAN tunnel. A host on the same MLAG pair can sometimes reach a peer locally without using VXLAN; correlate with fabric state and captures. Verify return paths.

For a TCP or UDP application test, start iPerf3 on another lab endpoint in one terminal (its actual name/IP must match your topology):

```bash
LAB=alpine-topology
sudo docker exec -it "clab-${LAB}-host4" iperf3 -s -B 10.10.20.12
```

In a second Ubuntu terminal, set the same variables and run:

```bash
LAB=alpine-topology
MH="clab-${LAB}-mlag-host"
sudo docker exec "$MH" iperf3 -c 10.10.20.12 -B 10.10.10.21 -t 60
```

In a third Ubuntu terminal, after verifying you are targeting the **container** rather than a host-side physical NIC, simulate a link failure:

```bash
LAB=alpine-topology
MH="clab-${LAB}-mlag-host"
sudo docker exec "$MH" ip link set eth1 down
sudo docker exec "$MH" cat /proc/net/bonding/bond0
```

Check that one member remains in the active aggregator and observe packet loss/application continuity. Restore eth1 and allow it to fully rejoin before testing the other member:

```bash
sudo docker exec "$MH" ip link set eth1 up
sudo docker exec "$MH" cat /proc/net/bonding/bond0
# Wait until both members have joined and are forwarding.
sudo docker exec "$MH" ip link set eth2 down
sudo docker exec "$MH" cat /proc/net/bonding/bond0
sudo docker exec "$MH" ip link set eth2 up
sudo docker exec "$MH" cat /proc/net/bonding/bond0
```

Also check `show port-channel summary` and `show lacp neighbor` on both leaf switches during each transition.

For a simpler continuous probe, use `sudo docker exec -it "$MH" ping -I bond0 10.10.20.12` in one terminal while disabling and restoring members in another. Stop tests with Ctrl+C.

Compare interface packet counters to see which bond members actually forward traffic:

```bash
sudo docker exec "$MH" ip -s link show eth1
sudo docker exec "$MH" ip -s link show eth2
```

An individual flow will often use just one member because bonding hashes flows across links. With the example `layer2+3` policy, several TCP streams between the same pair of IPs may still pick the same link; use multiple destination/source IP pairs to examine distribution. Do not infer ASIC forwarding capacity from container-based results.

Further controlled lab-only exercises:

- MLAG peer switch failure and restoration.
- MLAG peer-link failure and split-brain protection.
- Leaf uplink failure with a functioning redundant fabric path.
- LACP fast versus slow periodic behavior.
- Simultaneous failures only after baseline single-failure testing.

Do not run disruptive switch failure tests against an infrastructure port or production server. Check the intended endpoint path and have a restoration procedure before beginning each test.

### 9.7 Static EtherChannel alternative

Arista recommends LACP rather than static port-channels for MLAG. Static aggregation can silently forward into a miswired or inconsistently configured channel because it has no negotiation, so reserve it for a deliberate controlled comparison.

For a static variant of the same endpoint, change the first `exec` line in your topology to:

```yaml
- ip link add bond0 type bond mode balance-xor miimon 100 xmit_hash_policy layer2+3
```

Leave the other interface setup and addressing commands unchanged. On **both** leaves, configure the corresponding port-channel members with `channel-group 10 mode on` instead of `mode active`.

Never mix LACP mode with static mode on the two sides of the same aggregate. Plan the transition: disable/remove old port-channel membership before changing its mode or moving links. Update both ends while the test links are inactive, redeploy the Linux endpoint, and verify forwarding. Keep `mlag 10` and VLAN settings consistent. Existing port-channel membership may need to be removed and recreated to change mode on EOS; verify the commands for your release.

Verify the Linux bond with `cat /proc/net/bonding/bond0` (expect XOR mode and both link states), and verify both EOS port-channel members. No LACP neighbors are expected in static mode. Test traffic and single-member failure just as above.

### 9.8 Optional: trunked bonded endpoints

For multi-VLAN applications, you can use VLAN-tagged subinterfaces on the logical bond, for example `bond0.10` and `bond0.20`. This is an alternative design, not something to add on top of the access-port host configuration.

- Configure Port-Channel10 as a trunk carrying VLANs 10 and 20 on both peers, with compatible native VLAN settings.
- Keep the same bond member and LACP configuration, including the final LLDP startup command on eth1,eth2 (do not start a second daemon on the tagged subinterfaces).
- Replace the untagged `bond0` address and route commands in the host's topology with VLAN subinterfaces and their IPs. Use unique IPs for the test host and an appropriate routing policy. The underlying bond remains unnumbered for these tagged networks.

Example replacement YAML `exec` entries after `bond0` has been brought up:

```yaml
- ip link add link bond0 name bond0.10 type vlan id 10
- ip link add link bond0 name bond0.20 type vlan id 20
- ip link set bond0.10 up
- ip link set bond0.20 up
- ip addr replace 10.10.10.21/24 dev bond0.10
- ip addr replace 10.10.20.21/24 dev bond0.20
```

Both subnets are directly connected in this example. When validating inter-VLAN routing through the fabric, use separate hosts/VLANs or appropriate routing policies; a multihomed endpoint may send traffic directly through its other local VLAN instead of a fabric gateway.

If VLAN interface creation fails, check for 802.1Q kernel support (e.g., `grep '^CONFIG_VLAN_8021Q=' "/boot/config-$(uname -r)"`), and load the Ubuntu `8021q` module if available and not already loaded. Do not change physical server trunk settings merely because a virtual endpoint needs tagged interfaces.

---

## 10. Test the EVPN fabric with real traffic

The examples below use the confirmed top-level `name: alpine-topology`. Verify the actual YAML name with `grep '^name:' alpine-topology.clab.yml` from the topology's directory and confirm the container names in `clab inspect`. Set `LAB` to the actual name, not the filename, and run these shell variables in **each terminal session** used in the tests:

```bash
LAB=alpine-topology
H1="clab-${LAB}-host1"
H2="clab-${LAB}-host2"
H3="clab-${LAB}-host3"
H4="clab-${LAB}-host4"
sudo docker ps --format '{{.Names}}'
```

Use your actual container names from `containerlab inspect` if you have customized naming or prefixes.

### 10.1 Validate the route before testing the fabric

```bash
sudo docker exec "$H1" ip -br addr
sudo docker exec "$H1" ip route
sudo docker exec "$H1" ip route get 10.10.10.12
sudo docker exec "$H1" ip route get 10.10.20.12
```

Expected: the destination in VLAN 10 is reachable directly via `eth1`; the VLAN 20 destination uses the gateway 10.10.10.1 via `eth1`. If you see `eth0` for these tests, fix the route and addressing before continuing.

Do not test host-to-host with only the container management names or management IPs. Doing so could accidentally bypass the EVPN fabric using Docker's shared management network.

### 10.2 Run the connectivity matrix

```bash
# Same VLAN, different MLAG peer leaf: L2 reachability.
sudo docker exec "$H1" ping -c 4 -I eth1 10.10.10.12
sudo docker exec "$H2" ping -c 4 -I eth1 10.10.20.12

# Different VLANs, same leaf: local IRB, if configured.
sudo docker exec "$H1" ping -c 4 -I eth1 10.10.20.11

# Different VLANs, different leaf: inter-VLAN routing across the fabric.
sudo docker exec "$H1" ping -c 4 -I eth1 10.10.20.12
sudo docker exec "$H4" ping -c 4 -I eth1 10.10.10.11
```

| Test | Successful result validates |
|---|---|
| H1 → H3 | Same-VLAN connectivity across VTEPs |
| H2 → H4 | A second L2 VNI |
| H1 → H2 | Local inter-VLAN routing |
| H1 → H4 | Cross-fabric inter-VLAN connectivity |
| H4 → H1 | Reverse path |

Successful pings prove endpoint reachability, not necessarily the exact EVPN control-plane mechanisms or symmetric versus asymmetric IRB. Correlate the tests with EOS control-plane, forwarding and VXLAN state.

### 10.3 TCP and UDP iPerf3

Terminal 1 — start a server on host3 bound to its fabric IP:

```bash
sudo docker exec -it "$H3" iperf3 -s -B 10.10.10.12
```

Terminal 2 — run clients on host1:

```bash
# Same-VLAN TCP, 10 seconds
sudo docker exec "$H1" iperf3 -c 10.10.10.12 -B 10.10.10.11 -t 10

# Reverse-direction TCP
sudo docker exec "$H1" iperf3 -c 10.10.10.12 -B 10.10.10.11 -R -t 10

# UDP at a modest initial offered load
sudo docker exec "$H1" iperf3 -c 10.10.10.12 -B 10.10.10.11 -u -b 10M -t 10
```

Repeat by running the server on host4 at `10.10.20.12` and the client on host1 to exercise the inter-VLAN path.

Use moderate traffic rates at first. iPerf3 itself consumes CPU, and cEOS is a containerized NOS rather than a hardware ASIC forwarding benchmark. Do not interpret throughput measured on this single Ubuntu server as hardware line-rate performance.

### 10.4 HTTP: headless application testing

Terminal 1 — start a simple HTTP service on host4:

```bash
sudo docker exec -it "$H4" sh -c '
mkdir -p /tmp/www
printf "Hello from host4 across VXLAN EVPN\n" >/tmp/www/index.html
exec python3 -m http.server 8080 --bind 10.10.20.12 --directory /tmp/www
'
```

Terminal 2 — access the application from host1:

```bash
sudo docker exec "$H1" curl --interface 10.10.10.11 -fsS http://10.10.20.12:8080/
```

Expected output:

```text
Hello from host4 across VXLAN EVPN
```

Test TCP port reachability without a full HTTP request:

```bash
sudo docker exec "$H1" nc -vz -w 3 10.10.20.12 8080
```

This is a deliberately simple lab-only HTTP server. It is not a hardened production web service.

### 10.5 Packet captures and troubleshooting

```bash
sudo docker exec "$H1" ip neigh show dev eth1
sudo docker exec "$H1" ip link show eth1
sudo docker exec -it "$H1" tcpdump -ni eth1 'arp or icmp'
```

While tcpdump is running, send a ping from a different terminal. The endpoint capture sees ordinary Ethernet/IP traffic; VXLAN encapsulation occurs on VTEPs, not on these ordinary access hosts.

To capture HTTP or iPerf traffic:

```bash
sudo docker exec -it "$H1" tcpdump -ni eth1 'tcp port 8080 or port 5201'
```

On a suitable underlay link or mirrored capture point, use a filter for VXLAN's typical UDP destination port 4789. The actual capture interface depends on your cEOS topology.

To copy a capture to Ubuntu:

```bash
# Terminal 1: capture a limited number of packets; generate traffic
# from a second terminal while the capture runs.
sudo docker exec -it "$H1" tcpdump -ni eth1 -c 20 -w /tmp/host1.pcap

# After the capture completes:
sudo docker cp "$H1":/tmp/host1.pcap ./host1.pcap
sudo chown "$(id -u):$(id -g)" ./host1.pcap
```

### 10.6 MTU testing

```bash
# Check standard 1500-byte IPv4 IP MTU end to end (1472-byte ICMP payload).
sudo docker exec "$H1" ping -c 3 -M do -s 1472 10.10.10.12
```

Only after configuring an adequate jumbo MTU on the host interfaces and the complete underlying forwarding path, try:

```bash
sudo docker exec "$H1" ping -c 3 -M do -s 8972 10.10.10.12
```

VXLAN adds encapsulation overhead, so the underlay must accommodate the inner frame plus outer headers. A jumbo ping will fail if the endpoint interface is still configured for 1500 bytes or the underlay does not support the resulting encapsulated packet.

### 10.7 EOS-side validation

On your appropriate leaf CLI, examine commands such as:

```text
show interfaces status
show lldp neighbors
show vlan
show vxlan vni
show vxlan address-table
show bgp evpn summary
show bgp evpn route-type mac-ip
show bgp evpn route-type ip-prefix
show ip route
show ip arp
```

Exact commands and output vary with the EOS release and fabric configuration. Check MAC learning, remote VTEP reachability, EVPN sessions, Type 2 MAC/IP advertisements, and relevant Type 5 prefixes if your design advertises them. Test inter-VLAN routing separately from basic L2 bridging. For a convergence exercise, record a continuous ping and deliberately change a **lab-only** redundant link under controlled conditions; restore the link afterward.

---

## 11. Optional observability lab: cEOS flow export, GoFlow2 and ClickHouse

Once the Alpine hosts, MLAG and VXLAN/EVPN connectivity are working, add this independent observability layer. **None of the software in this section is required to build or deploy the Alpine image.** You can install it later, or on a different server, to preserve memory for your cEOS fabric.

The central question is not whether ClickHouse can store the data — it can — but whether your specific cEOS-lab image actually generates the flow records you need. Test that before investing time in the analytics pipeline.

### 11.1 What Arista supports: NetFlow, IPFIX and sFlow

| Method | EOS support | What is exported | Usual collector UDP port |
|---|---|---|---:|
| Cisco NetFlow v5/v9 | Not the normal native EOS export mechanism | Vendor-originated flow record formats | 2055 (conventional) |
| IPFIX (version 10) | EOS Sampled Flow Tracking; platform-dependent | Template-based, aggregated IP flow records | 4739 |
| Hardware Flow Tracking | Supported on specific switching hardware | Hardware-tracked flow records, exported using IPFIX | 4739 |
| sFlow v5 | Widely supported on physical EOS switches | Packet header samples and periodically sampled interface counters | 6343 |

IPFIX is the IETF-standardized evolution of NetFlow v9. EOS calls its IPFIX implementation Flow Tracking. A sampled tracker can report the five-tuple, VRF and VLAN information, along with other supported record fields. Exact records depend on hardware, EOS release and configuration. sFlow instead sends samples (which a collector can analyze) and counters.

EOS 4.37.1F documents that sampled flow tracking and sFlow cannot be active simultaneously on the same device. The sampled flow export path also has ECMP limitations. Configure one method at a time and use an unambiguous management path to the collector.

**Important cEOS-lab limitation:** These features are normally dependent on the data plane/platform. I have not verified functional sFlow or IPFIX forwarding/export on your particular cEOS-lab 4.37.1F container image. The EOS CLI accepting configuration or sending templates is not proof that it is sampling and exporting real traffic. Use the test procedure below. Do not expect hardware flow tracking in a software-only lab solely because a command exists.

### 11.2 Choose an architecture

```text
   Alpine hosts <-- application traffic --> cEOS leaf/spine fabric
                                              |
                                          IPFIX or sFlow
                                          UDP management path
                                              |
                                     Flow collector / decoder
                                              |
                                       Normalize and enrich
                                              |
                                           ClickHouse
                                              |
                               SQL, Python, Streamlit, Grafana
```

ClickHouse is a column-oriented analytical database, not a native NetFlow/IPFIX or sFlow UDP decoder. The collector decodes datagrams and emits structured records. ClickHouse efficiently stores and aggregates many records by time, exporter, address, application, interface or other fields.

| Approach | Components | Relative complexity | Why choose it |
|---|---|---|---|
| **Lightweight custom stack (recommended first)** | GoFlow2 + Python + ClickHouse; optional Streamlit or Grafana | Low to moderate; no Kafka needed for this small lab | Learn the end-to-end pipeline, customize schema and enrichment |
| Akvorado | Inlet/outlet, orchestrator, console, Kafka, ClickHouse | Higher, but prebuilt | Ready-made flow collection, enrichment, dashboards and SQL-backed analytics |
| pmacct | Collection, accounting and configurable outputs | Moderate | More custom telemetry processing |
| nfdump / nfcapd / sfcapd | File-based NetFlow/IPFIX or sFlow collection and CLI reporting | Low | Verify flow exports before introducing a database |

Akvorado already integrates ClickHouse, accepts NetFlow/IPFIX and sFlow, enriches flow records with interface metadata, and provides a web application. Its official installation guide recommends four vCPUs, at least 8 GB RAM for the complete setup (32 GB is preferable), and 100 GB disk (50 GB minimum). For a memory-constrained cEOS lab, it may be better on another host or VM. Explore the [live demo](https://demo.akvorado.net/) before installing it.

### 11.3 Stage 1 — deploy only the lightweight flow collector

Run the collector as a separate Docker container, not as part of your Alpine endpoint image. This allows you to shut it down without replacing your hosts or fabric.

From Ubuntu, use the new development lab directory. The sample container name uses the confirmed top-level lab name `alpine-topology`; inspect and use the actual lab directory:

```bash
cd ~/containerlabs/arista_dc_lab_vxlan_evpn
mkdir -p observability
cd observability

sudo docker network ls
sudo docker ps --format '{{.Names}}'
sudo docker inspect clab-alpine-topology-leaf1 --format '{{range $name, $cfg := .NetworkSettings.Networks}}{{println $name $cfg.IPAddress}}{{end}}'
```

Replace the leaf container name with the one reported by containerlab inspect. Identify its management network (often `clab`); do not use a guessed network in the next step.

```bash
MGMT_NET=clab
sudo docker network inspect "$MGMT_NET"
```

The following creates a GoFlow2 collector attached directly to the lab management network, with no UDP ports published to the physical Ubuntu LAN. The v2 image tag follows the GoFlow2 v2 branch; for strict reproducibility, record the image digest from the inspect command. Both listen URIs are explicit so IPFIX uses its typical 4739 port rather than GoFlow2's default 2055.

```bash
sudo docker pull netsampler/goflow2:v2
sudo docker image inspect netsampler/goflow2:v2 --format '{{json .RepoDigests}}'
sudo docker run --rm netsampler/goflow2:v2 -help

sudo docker run -d --name netlab-goflow --network "$MGMT_NET" \
  --log-opt max-size=20m --log-opt max-file=3 \
  netsampler/goflow2:v2 \
  -listen 'sflow://:6343,netflow://:4739' -format json
```

If your selected GoFlow2 release has different flags, use the output of `-help` and the upstream README to adapt them. If the named container already exists, inspect it before deciding to reuse or remove it; don't create duplicates.

```bash
sudo docker ps --filter name=netlab-goflow
sudo docker logs --tail 20 netlab-goflow
sudo docker inspect netlab-goflow --format '{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}'
```

Note the actual collector IPv4 address. The examples below use `172.20.20.250` purely as a placeholder; replace it with the real address. Your collector IP may change if the container is recreated. The switch can send using its management interface and management VRF, while the Alpine test traffic continues to follow its data-plane routes.

### 11.4 Stage 2 — check and configure one cEOS leaf

On the EOS CLI, inspect the local version, available commands and the management address/VRF:

```text
show version
show vrf
show ip interface brief
show flow tracking sampled
show flow tracking sampled counters
show flow tracking sampled flow-table
show sflow
show sflow interfaces
```

Use the CLI's `?` help if a command is absent. Pick one lab leaf and one appropriate ingress data interface, such as the port connected to an Alpine host. The examples below assume `Management1` is in the default VRF and `Ethernet5` is the selected data interface. Check your real interface names, VRF, and existing settings; for LAG/MLAG, EOS may require applying the tracker to the logical Port-Channel interface instead.

First verify connectivity to the collector using the management VRF (if one is configured, substitute its name):

```text
ping 172.20.20.250
ping vrf MGMT 172.20.20.250
```

Use only the variant that corresponds to the switch's actual routing instance and collector address. If this fails, resolve the management routing before adding sampling.

#### Option A — sample traffic and export IPFIX

This example uses the EOS 4.37.1F documented command structure. Save/record the existing sampling configuration first, and use only on your isolated test switch.

```text
configure terminal
   no sflow run
   flow tracking sampled
      sample 1024
      tracker LAB
         record export on interval 30000
         record export on inactive timeout 30000
         exporter GOFLOW
            local interface Management1
            collector 172.20.20.250 port 4739
         exit
      exit
      no shutdown
   exit
   interface Ethernet5
      flow tracker sampled LAB
   exit
end
```

The sample rate is 1 in 1024 packets, within EOS's documented range for sampled flow tracking. Use `show flow tracking sampled` to verify the selected source interface and exporter VRF; if your management interface is in a dedicated VRF, use the CLI help and documentation for that exact platform to ensure the exporter uses it. Do not modify the physical Ubuntu server's network for this test.

The `no sflow run` command disables global sFlow; also check any VRF-specific sFlow configuration. If sampled flow tracking is unavailable or shows no activity despite valid test traffic and reachability, try Option B instead. Remove/disable the test tracker and its interface attachment before changing methods; if your lab has other flow trackers, don't erase their configuration.

```text
show flow tracking sampled
show flow tracking sampled counters
show flow tracking sampled flow-table
show flow tracking sampled ipfix options-table
```

Look for active tracker, correct collector IP/port, source IP, flow creation, packets and **flow records** exported. Seeing exported messages without flow records may indicate options/templates only.

#### Option B — sFlow sampling

Use this alternative if IPFIX is not available or you want to compare methods. Ensure sampled flow tracking is disabled first.

Example for a collector reached in the default VRF:

```text
configure terminal
   sflow sample 1024
   sflow polling-interval 20
   sflow source-interface Management1
   sflow destination 172.20.20.250 6343
   sflow run
end
```

If management traffic uses a named VRF, use the EOS VRF-specific `sflow vrf MGMT destination 172.20.20.250 port 6343`, `sflow vrf MGMT source-interface Management1`, and `sflow vrf MGMT run` configuration instead of the default-VRF destination/source/run commands; adapt the actual VRF name. Check `show sflow interfaces` and the EOS interface command help to ensure flow sampling (not just counters) is enabled on the relevant data interface(s).

```text
show sflow
show sflow interfaces
```

Save the working switch configurations if desired after testing. These are configuration examples derived from the EOS manual, not a claim that the cEOS-lab data plane supports the features.

### 11.5 Stage 3 — verify real export traffic using the Alpine hosts

On Ubuntu, in one terminal:

```bash
sudo tcpdump -ni any 'udp port 4739 or udp port 6343'
```

In another terminal, follow decoded flow records:

```bash
sudo docker logs -f netlab-goflow
```

Generate substantial but modest-rate data-plane traffic between Alpine hosts on different leaves, for example:

```bash
# Terminal 1 on Ubuntu: start the server
sudo docker exec -it clab-alpine-topology-host4 iperf3 -s -B 10.10.20.12

# Terminal 2 (separate session): generate controlled UDP traffic
sudo docker exec clab-alpine-topology-host1 iperf3 -c 10.10.20.12 -B 10.10.10.11 -u -b 10M -t 90
```

Use the actual names and addresses in your topology. Ensure the tracked switch interface actually sees the traffic. At a 1:1024 sample rate, a few pings may generate no samples; allow time for templates/options and export timer intervals. GoFlow2 requires the relevant IPFIX template and sampling information to interpret the records. Do not raise load excessively merely to force a result.

What success looks like:

1. UDP datagrams arrive at the collector (tcpdump).
2. The switch's export counters indicate real flow data or sFlow packet samples.
3. GoFlow2 prints decoded records with the correct source/destination fabric IPs, protocol, ports, exporter/sampler identity, packet/byte information and sampling rate where available.
4. The records correspond to your deliberate iPerf3 or HTTP test, rather than management traffic.

| Symptom | Check |
|---|---|
| No datagrams | Collector IP and UDP port, management VRF and connectivity, exporter status and cEOS platform support |
| Datagrams but no decoded flows | IPFIX template arrival, observation domain, sampling/options records, protocol/port mismatch |
| Only sFlow interface counters | Packet sampling and selection of the correct ingress data interfaces |
| Decoded flows have incorrect addresses | Confirm the traffic is on the fabric path; understand whether the sampling point sees inner or outer VXLAN headers |
| No actual flows despite valid configuration and generated traffic | cEOS-lab may lack the emulated dataplane feature. Do not mistake configuration support for export support. |

If neither method works from cEOS-lab, you can still learn the ClickHouse pipeline using the clearly labeled synthetic record in Section 11.8, a packet-capture-derived lab flow exporter, or a physical switch known to support flow export. Records generated by an endpoint are not proof of cEOS export.

### 11.6 Stage 4 — run ClickHouse separately (only after deciding to collect data)

Check available RAM, storage, and CPU features first:

```bash
free -h
df -h /
lscpu
grep -qw avx2 /proc/cpuinfo && echo "AVX2 flag present" || echo "AVX2 flag not detected"
sudo docker stats --no-stream
```

ClickHouse 26.6 and newer require x86-64-v3 instruction support on amd64 (including AVX2). Your Ubuntu kernel architecture alone does not prove that these instructions are available. A VM can hide CPU features. Check the full published requirements; if unsuitable, select a supported compatible ClickHouse release or use another machine. The 26.8 LTS branch is current at the date of the guide and the example deliberately pins the verified patch tag `26.8.76.5`. Consult release notes and update tags deliberately.

This lab runs one standalone ClickHouse server without Kafka. The named volume persists independently of the cEOS lab. Only the HTTP database port is exposed, bound to the Ubuntu loopback interface, so Python running on Ubuntu can connect without making the database publicly accessible. No changes to your Alpine image are needed.

From your observability directory, inspect for existing names before creating the database:

```bash
cd ~/containerlabs/arista_dc_lab_vxlan_evpn/observability
sudo docker ps -a --filter name=netlab-clickhouse
sudo docker volume ls
```

If this is a new instance, make a private file with a random password. Do not overwrite an existing credential file; retain it if reusing the persistent database. Keep it out of Git.

```bash
umask 077
if [ ! -f clickhouse.env ]; then
  python3 -c 'import secrets; print("CLICKHOUSE_PASSWORD=" + secrets.token_hex(24))' > clickhouse.env
fi
chmod 600 clickhouse.env

sudo docker volume create netlab-clickhouse-data
sudo docker run -d --name netlab-clickhouse \
  --env-file "$PWD/clickhouse.env" \
  -e CLICKHOUSE_DB=netlab \
  -e CLICKHOUSE_USER=flowlab \
  -p 127.0.0.1:8123:8123 \
  -v netlab-clickhouse-data:/var/lib/clickhouse \
  --ulimit nofile=262144:262144 \
  clickhouse/clickhouse-server:26.8.76.5
```

Wait for the service to initialize, then check it:

```bash
sudo docker logs --tail 30 netlab-clickhouse
sudo docker ps --filter name=netlab-clickhouse
curl -fsS http://127.0.0.1:8123/ping
sudo docker stats --no-stream netlab-clickhouse netlab-goflow
```

Expected HTTP health response: `Ok.` This is not a substitute for the authenticated SQL test below. The credentials in container environment variables are visible to authorized Docker administrators; this setup is intended for an isolated personal lab, not production. Do not publish the database unauthenticated or on all host interfaces.

### 11.7 Stage 5 — load decoded flow records into ClickHouse using Python

The following is a deliberately simple batch-import experiment, not a production continuous collector. It decodes GoFlow2's normalized JSON output, keeps the original record for later enrichment, and inserts batches rather than one database transaction per flow. The schema uses strings for IP addresses for simplicity and a seven-day TTL for the small lab. Later, you can use native IPv4/IPv6 types or a unified IP representation, derived columns, materialized views, and more appropriate sorting keys.

Install the Python client in a virtual environment using your existing uv workflow on Ubuntu:

```bash
cd ~/containerlabs/arista_dc_lab_vxlan_evpn/observability
uv venv
uv pip install clickhouse-connect
```

If uv is not installed there, use `python3 -m venv .venv` followed by `.venv/bin/pip install clickhouse-connect` (you may need Ubuntu's matching python3-venv package). No Python package installation on every Alpine endpoint is necessary.

Create the importer:

```bash
cat > ingest_flows.py <<'PYTHON'
import json
import os
import sys
from datetime import datetime, timezone
from ipaddress import ip_address

import clickhouse_connect

client = clickhouse_connect.get_client(
    host="127.0.0.1",
    port=8123,
    username="flowlab",
    password=os.environ["CLICKHOUSE_PASSWORD"],
    database="netlab",
)

client.command("""
CREATE TABLE IF NOT EXISTS flows
(
    ts DateTime64(3, 'UTC'),
    export_type LowCardinality(String),
    exporter String,
    src_ip String,
    dst_ip String,
    proto LowCardinality(String),
    src_port UInt16,
    dst_port UInt16,
    bytes UInt64,
    packets UInt64,
    sampling_rate Nullable(UInt64),
    raw_json String
)
ENGINE = MergeTree
ORDER BY (exporter, ts, src_ip, dst_ip)
TTL toDateTime(ts) + INTERVAL 7 DAY
""")

columns = [
    "ts", "export_type", "exporter", "src_ip", "dst_ip", "proto",
    "src_port", "dst_port", "bytes", "packets", "sampling_rate",
    "raw_json",
]

batch = []
inserted = skipped = 0

def flush():
    global inserted
    if batch:
        client.insert("flows", batch, column_names=columns)
        inserted += len(batch)
        batch.clear()

for line in sys.stdin:
    try:
        flow = json.loads(line)
        if not isinstance(flow, dict):
            raise ValueError("Expected a JSON object")
        # Skip non-flow messages such as logs, templates, and counters.
        ts_ns = int(flow["time_received_ns"])
        if ts_ns <= 0:
            raise ValueError("Missing receive timestamp")
        ts = datetime.fromtimestamp(ts_ns / 1_000_000_000, timezone.utc)
        exporter = str(ip_address(flow["sampler_address"]))
        src = str(ip_address(flow["src_addr"]))
        dst = str(ip_address(flow["dst_addr"]))
        kind = str(flow["type"])
        raw_bytes = int(flow["bytes"])
        packets = int(flow["packets"])
        src_port = int(flow.get("src_port", 0))
        dst_port = int(flow.get("dst_port", 0))
        rate = int(flow.get("sampling_rate") or 0)
        if not (0 <= src_port <= 65535 and 0 <= dst_port <= 65535):
            raise ValueError("Invalid port")
        if min(raw_bytes, packets, rate) < 0:
            raise ValueError("Invalid counter or sampling rate")
        batch.append([
            ts, kind, exporter, src, dst, str(flow.get("proto", "")),
            src_port, dst_port, raw_bytes, packets, rate or None,
            json.dumps(flow, separators=(",", ":")),
        ])
    except (ValueError, TypeError, KeyError, OverflowError, OSError):
        skipped += 1
        continue
    if len(batch) >= 500:
        flush()

flush()
print(f"Inserted {inserted} records; skipped {skipped}", file=sys.stderr)
PYTHON
```

This uses GoFlow2's documented default JSON names, including `time_received_ns`, `sampler_address`, `src_addr`, `dst_addr`, `bytes`, `packets` and `sampling_rate`. If your version or custom mapping emits different field names, adapt the normalizer after inspecting an actual record.

The importer stores the original reported counters, not automatically sampling-adjusted byte totals. A missing or zero sampling rate is treated as unknown. It uses collection time for the time axis, not necessarily flow start time. Preserve additional exporter/observation-domain, VRF, VLAN, VNI and interface fields when available; later schema changes can formalize those fields instead of assuming they exist.

Capture a finite JSON snapshot from GoFlow2 (without allocating a TTY, so stdout and stderr are separate):

```bash
cd ~/containerlabs/arista_dc_lab_vxlan_evpn/observability
sudo docker logs --since 10m netlab-goflow > flows.jsonl
wc -l flows.jsonl
head -n 2 flows.jsonl
```

Load the password into your current shell from the locally generated credential file, then import the snapshot:

```bash
set -a
. ./clickhouse.env
set +a
.venv/bin/python ingest_flows.py < flows.jsonl
```

Use the `Inserted` count as a first check. Do not reimport the same snapshot unless you intentionally want duplicate rows. This example is append-only and does not implement exactly-once processing, persistent queueing, a checkpoint, or timed flushing for a continuous stream. It reads a finite input and flushes the remainder at EOF. For ongoing collection move to a dedicated service, durable buffering and idempotence, or Akvorado/Kafka. Make sure the collector's rotated logs are retained only as long as intended.

### 11.8 Verify the database independently using synthetic data if needed

If cEOS does not export traffic, verify the ingestion and query stages without falsely attributing data to a switch. The following creates **one synthetic test record** with documentation IP addresses and an unmistakable type label:

```bash
.venv/bin/python - <<'PYTHON' > synthetic.jsonl
import json
import time

print(json.dumps({
    "type": "LAB_SYNTHETIC",
    "time_received_ns": time.time_ns(),
    "sampler_address": "192.0.2.1",
    "src_addr": "192.0.2.11",
    "dst_addr": "192.0.2.12",
    "proto": "TCP",
    "src_port": 50000,
    "dst_port": 443,
    "bytes": 4096,
    "packets": 4,
    "sampling_rate": 1,
}))
PYTHON
.venv/bin/python ingest_flows.py < synthetic.jsonl
```

Open an authenticated ClickHouse SQL shell inside its own container:

```bash
sudo docker exec -it netlab-clickhouse sh -c 'exec clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" --database netlab'
```

At the ClickHouse prompt:

```sql
SELECT version();
SELECT count() FROM flows;
SELECT export_type, count() FROM flows GROUP BY export_type;
SELECT ts, exporter, src_ip, dst_ip, proto, bytes, sampling_rate
FROM flows
ORDER BY ts DESC
LIMIT 10;
```

Type `exit` to return to Ubuntu. The synthetic row proves the database path only. Do not treat it as evidence of actual cEOS sampling.

### 11.9 Example analytics and correlation with SuzieQ

Example 1 — top observed IPFIX conversations, by exporter, in the last hour:

```sql
SELECT
    exporter,
    src_ip,
    dst_ip,
    sum(bytes) AS reported_bytes,
    sum(packets) AS reported_packets,
    count() AS records
FROM flows
WHERE ts >= now() - INTERVAL 1 HOUR
  AND export_type = 'IPFIX'
GROUP BY exporter, src_ip, dst_ip
ORDER BY reported_bytes DESC
LIMIT 10;
```

Example 2 — minute-by-minute observed IPFIX volume by exporter:

```sql
SELECT
    toStartOfMinute(ts) AS minute,
    exporter,
    sum(bytes) AS reported_bytes
FROM flows
WHERE ts >= now() - INTERVAL 30 MINUTE
  AND export_type = 'IPFIX'
GROUP BY minute, exporter
ORDER BY minute, exporter;
```

If collecting sFlow instead, analyze records of type `SFLOW_5` separately. Treat raw reported bytes as sampled/reported volume, not necessarily total wire traffic. Validate the exporter and collector counter semantics before scaling; a naive multiplication can double-scale already-normalized records. Avoid summing the same packets across several observation points as if they were unique bytes.

Combine ClickHouse with your existing network observability workflow:

| Data source | Purpose |
|---|---|
| SuzieQ | Time-stamped network state, interface details, topology, routing, ARP/MAC tables, BGP and EVPN state as supported by the poller |
| ClickHouse | Historical observed traffic records, summarized conversations and usage |
| Python | Time-aware enrichment from interface indices, exporter inventory, VRF, VLAN and VNI mappings; compare observed traffic with intended policy |
| Streamlit or Grafana | Visualize top talkers, time series, communication patterns and test outcomes |
| Akvorado console | Alternative ready-made flow exploration interface backed by ClickHouse |

Keep the observation point, time, and tenant/VRF identity with your flow records. Overlapping tenant addressing makes raw IP-only joins unreliable; join flow records to device/VRF/interface state as of the observation time. Do not assume the exporter sends the inner VXLAN five-tuple, VNI or VRF on all interfaces; inspect records and correlate with EOS forwarding state and SuzieQ.

Examples to explore when the pipeline works:

- Top talkers and application conversations in each VRF/VLAN.
- East-west versus north-south classification with topology/interface metadata.
- Controlled leaf, MLAG-member, and uplink failure scenarios using flow counts over time plus ping and iPerf3 measurements.
- Observed endpoint communications versus your intended segmentation policy. Absence of sampled records is not proof that a communication never occurred.
- Correlation of remote MAC/IP and EVPN routes with actual traffic patterns.
- Comparing flow-record volume and the network state reported by SuzieQ.

### 11.10 Run, stop, and monitor the observability stack

```bash
sudo docker stats --no-stream netlab-goflow netlab-clickhouse
sudo docker system df
sudo docker logs --tail 10 netlab-goflow
sudo docker logs --tail 10 netlab-clickhouse
```

When you're not working on observability, stop the separate containers to release memory:

```bash
sudo docker stop netlab-goflow netlab-clickhouse
```

Restart them when needed:

```bash
sudo docker start netlab-clickhouse netlab-goflow
sudo docker inspect netlab-goflow --format '{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}'
```

Confirm the exporter is still configured for the correct collector address.

Before destroying a lab that owns the management network, first export any desired GoFlow2 logs and remove the collector container (even a stopped container may retain the lab network attachment):

```bash
sudo docker logs netlab-goflow > final-flows.jsonl
sudo docker stop netlab-goflow
sudo docker rm netlab-goflow
```

Recreate the collector after redeploying the lab. ClickHouse is on its own Docker network with a named persistent volume, so destroying the cEOS lab does not destroy historical flow data. Stopping its container also does not delete that volume. Do not remove `netlab-clickhouse-data` unless you intentionally want to erase the database. Unset the password in your current shell when done:

```bash
unset CLICKHOUSE_PASSWORD
```

### 11.11 Suggested learning sequence

1. Build and smoke-test the Alpine image.
2. Bring up the cEOS VXLAN/EVPN and MLAG fabric.
3. Verify real IPFIX or sFlow records from one switch before turning sampling on everywhere.
4. Deploy GoFlow2 and verify decoded output.
5. Add ClickHouse and run a small authenticated batch-ingestion test.
6. Add Python-based enrichment, SuzieQ correlation, and Streamlit or Grafana.
7. Move to Akvorado if you prefer a prebuilt flow analytics stack. Follow its official tutorial and Compose setup rather than installing Kafka separately by guessing version requirements.

Additional upstream references:

- [Arista EOS Sampled Flow Tracking and IPFIX](https://www.arista.com/en/um-eos/eos-sampled-flow-tracking)
- [Arista EOS sFlow](https://www.arista.com/en/um-eos/eos-sflow)
- [GoFlow2 source, documentation and examples](https://github.com/netsampler/goflow2)
- [GoFlow2 protocol and field mappings](https://github.com/netsampler/goflow2/blob/main/docs/protocols.md)
- [GoFlow2 Docker image](https://hub.docker.com/r/netsampler/goflow2)
- [ClickHouse installation documentation](https://clickhouse.com/docs/get-started/setup/install)
- [ClickHouse Docker configuration](https://github.com/ClickHouse/ClickHouse/blob/master/docker/server/README.md)
- [ClickHouse official Docker tags](https://hub.docker.com/r/clickhouse/clickhouse-server/tags)
- [ClickHouse Python integration](https://clickhouse.com/integrations/python)
- [Akvorado project](https://github.com/akvorado/akvorado)
- [Akvorado demo and documentation](https://demo.akvorado.net/)
- [Akvorado installation and resource requirements](https://github.com/akvorado/akvorado/blob/main/console/data/docs/10-install.md)

---

## 12. Keeping the lab thrifty with memory

Use measured values from the server:

```bash
free -h
sudo docker stats --no-stream
sudo docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}'
sudo docker system df
```

### Suggested strategy

| Node type | Usage |
|---|---|
| cEOS | Leaf, spine and border-leaf switches |
| netlab-host:1.1 | Ordinary hosts/endpoints |
| Ubuntu or Debian slim | Special applications needing glibc or richer package ecosystems |
| FRRouting container | Optional BGP-speaking external peers or external routing domains |

- Start with four Alpine hosts and two leaves; add spines and hosts according to your existing fabric design.
- Measure cEOS steady-state memory separately from host steady-state memory.
- Start application servers only when you need them. The image contains the tools, but idle packages do not require running processes. LLDP is a small resident daemon, intentionally enabled for topology discovery; measure its actual runtime impact along with SSH using Docker stats.
- Avoid imposing an arbitrary tiny memory limit during the first deployment. Measure idle and loaded consumption, then set sensible limits if needed and verify the tests still work.
- Use an Ubuntu or Debian image only when Alpine's musl libc or package differences cause compatibility issues.
- Docker storage use is separate from memory use. Multiple endpoints from one image share read-only layers, not all runtime memory.

### Optional: use an ultra-minimal host for ping-only tests

If you need many endpoints without SSH or Python, a separate Alpine variant can be much smaller. In a separate build directory, an example Dockerfile is:

```dockerfile
FROM alpine:3.25
RUN apk add --no-cache iproute2 iputils iperf3 curl
CMD ["sleep", "infinity"]
```

Tag it `netlab-minimal:1.0` instead. Manage it through `docker exec -it NAME sh`. This variant does not provide SSH or a Python HTTP server; use the full image for hosts you interact with often and run applications on.

### Optional: ready-made troubleshooting container

[netshoot](https://github.com/nicolaka/netshoot) is a useful existing network diagnostics image. Pin a known tag rather than relying on `latest` when reproducibility matters. It is not a substitute for the SSH setup in this runbook; if you need SSH, verify and configure the server.

---

## 13. Maintain, upgrade and reuse your endpoint image

Keep the Dockerfile, SSH configuration, startup script and relevant topology source in version control. Do not commit private keys, generated host keys, secrets, or sensitive lab configurations.

To refresh the base image and rebuild with updated packages, use a new tag so you can retain the original image during testing:

```bash
cd ~/docker_images/alpine_netlab/netlab-endpoints
sudo docker build --pull --no-cache -t netlab-host:1.2 .
sudo docker image ls netlab-host
```

Update the topology's image tag to `netlab-host:1.2`, repeat the smoke test using the new tag, and redeploy the appropriate lab after saving persistent state. Existing running containers do not automatically switch to the new image.

If you want to transfer the image to a second compatible Docker server:

```bash
sudo docker image save -o netlab-host-1.2.tar netlab-host:1.2
```

On the second Docker host after copying the tar file:

```bash
sudo docker image load -i netlab-host-1.2.tar
```

Transfer the topology and scripts separately. You do not need to transfer a private SSH key to use the image; mount the public key that corresponds to the private key on the SSH client.

### Cleanup only what you intend

```bash
sudo docker ps -a
sudo docker image ls
sudo docker system df
```

Destroy labs using their topology file. If you no longer need a specific old host image, ensure no required containers use it and remove only that tag:

```bash
sudo docker image rm netlab-host:1.0
```

Avoid broad prune commands on an existing cEOS lab server: images imported manually from a vendor may otherwise be removed when no container references them. See [Docker's prune documentation](https://docs.docker.com/engine/manage-resources/pruning/) before performing wider cleanup.

## 14. Troubleshooting

| Symptom | What to check |
|---|---|
| APT reports HashiCorp NO_PUBKEY FC9CA96ACA026560 | See the scoped HashiCorp key repair in Section 3; it is not a Docker repository error |
| Docker client works, daemon does not | `sudo systemctl status docker`, `sudo journalctl -u docker -n 100`, daemon/server version |
| Permission denied accessing Docker socket | Use sudo; don't change socket permissions |
| No IPFIX or sFlow records from cEOS | See Section 11: check actual export datagrams, templates, sampled-data counters and cEOS virtual platform support before deploying the database |
| ClickHouse ingestion yields no records | Confirm collector JSON fields, input file and parser skip count; use the clearly labeled synthetic row to validate only the data pipeline |
| Image fails to build | Confirm Docker networking, Alpine branch and package repositories, disk space, and build output |
| Host container exits immediately | `sudo docker logs CONTAINER`; verify `lab.pub` bind path and SSH startup configuration |
| SSH permission denied | Confirm user is `lab`, private key matches mounted public key, and SSH logs; try `ssh -vvv` |
| SSH host-key warning after lab redeployment | A fresh container generates fresh server keys; verify the new key, then remove only the old entry for that known lab hostname with `ssh-keygen -R HOSTNAME` |
| Bond creation fails | Verify Ubuntu kernel bonding support and the Docker capability test in Section 9; confirm the node has network administration permission |
| LACP bond has only one active member | Verify both fabric links, LACP partner system ID, active aggregator, MLAG state, port-channel VLAN and mode consistency |
| Alpine host absent from EOS LLDP neighbors | Confirm `lldpd` is installed and running on eth1 (or eth1,eth2 for the bond), allow time for advertisements, and check EOS LLDP receive/port state; see Section 8.4 |
| No eth1 in the container | Verify the topology link; a restarted Linux node may lose non-management interfaces; restore/redeploy using containerlab |
| Cannot ping on the same VLAN | Check host interface and mask, leaf port mode/VLAN, VNI mapping, VTEP reachability, EVPN and MAC learning |
| Same-VLAN works, inter-VLAN fails | Check explicit host route, SVI/gateway, VRF, L3VNI and IRB state |
| Ping works but HTTP fails | Check server binding, port, source/destination IP, and server logs |
| iPerf UDP loss or high CPU | Lower offered load, inspect Docker stats and cEOS CPU, and retest |
| Jumbo ping fails | Check endpoints, underlay and overlay encapsulation MTU end to end |
| Tests "work" through management network | Inspect `ip route get DESTINATION`; use the fabric IPs and bind client/server to fabric interfaces |

## 15. Quick reference: everyday workflow

```bash
# See running containers and resource use
sudo docker ps
sudo docker stats --no-stream

# Check all labs, then the designated production lab
SEA_TOPO="$HOME/containerlabs/clab-via-remote/sea_datacenter.clab.yml"
sudo clab inspect --all
sudo clab inspect -t "$SEA_TOPO"

# To restart SEA only, when already deployed and after saving:
# sudo clab save -t "$SEA_TOPO"
# sudo clab redeploy -t "$SEA_TOPO"
# For clearing the entire server and deploying SEA only, see Section 4.3.

# From the directory of the actual running development topology:
NEW_TOPO="$(realpath alpine-topology.clab.yml)"
sudo clab inspect -t "$NEW_TOPO"

# Enter a host in the new development lab (replace with its actual name)
sudo docker exec -it clab-alpine-topology-host1 bash

# SSH into a host
ssh -i ~/.ssh/netlab_ed25519 -o IdentitiesOnly=yes lab@clab-alpine-topology-host1

# Verify LLDP on a host from Ubuntu
sudo docker exec clab-alpine-topology-host3 lldpcli show neighbors

# Useful inside a host
ip -br addr
ip route
ip neigh
ping -c 3 10.10.10.12
curl http://10.10.20.12:8080/
exit
```

### References

Official documentation consulted December 25–26, 2026:

- [Docker Engine installation and upgrade on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [Docker Engine release notes](https://docs.docker.com/engine/release-notes/)
- [Docker resource cleanup guidance](https://docs.docker.com/engine/manage-resources/pruning/)
- [containerlab installation](https://containerlab.dev/install/)
- [containerlab Linux nodes](https://containerlab.dev/manual/kinds/linux/)
- [containerlab node configuration and exec](https://containerlab.dev/manual/nodes/)
- [containerlab cEOS nodes and persistent config](https://containerlab.dev/manual/kinds/ceos/)
- [containerlab quickstart](https://containerlab.dev/quickstart/)
- [containerlab version command](https://containerlab.dev/cmd/version/)
- [containerlab destroy command](https://containerlab.dev/cmd/destroy/)
- [containerlab save command](https://containerlab.dev/cmd/save/)
- [containerlab redeploy command](https://containerlab.dev/cmd/redeploy/)
- [containerlab configuration artifact persistence](https://containerlab.dev/manual/conf-artifacts/)
- [HashiCorp official Linux package index and signing key](https://apt.releases.hashicorp.com/index.html)
- [Alpine supported releases](https://www.alpinelinux.org/releases/)
- [Alpine v3.25 lldpd package](https://pkgs.alpinelinux.org/package/v3.25/community/x86_64/lldpd)
- [lldpd daemon and lldpcli usage](https://lldpd.github.io/usage.html)
- [Linux 5.15 kernel Ethernet bonding driver HOWTO](https://kernel.org/doc/html/v5.15/networking/bonding.html)
- [Netplan get command](https://netplan.readthedocs.io/en/0.106/netplan-get/)
- [Arista EOS — Port Channels and LACP](https://www.arista.com/en/um-eos/eos-port-channels-and-lacp)
- [Arista EOS — Multi-Chassis Link Aggregation](https://www.arista.com/en/um-eos/eos-multi-chassis-link-aggregation)

**Validation note:** This is a copy-and-paste runbook tailored to your supplied server information. The commands and examples were reviewed against the official documentation, but the HashiCorp key repair, Docker upgrade, targeted lab lifecycle operations, image build, smoke test, LLDP discovery and daemon startup on the bond, bonding/MLAG verification, EVPN deployment, cEOS flow export and ClickHouse pipeline have not been executed on your Ubuntu server. Check your real Ubuntu release, installed packaging method, containerlab version, topology node names, available access ports, and subnet plan before applying the changes.
