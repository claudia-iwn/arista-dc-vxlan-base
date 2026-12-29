# Arista cEOS Lab: Verify, Extract, Import and Tag a Docker Image

> **Before you start — getting the image.** You must download the
> cEOS-lab archive yourself from Arista's website (arista.com). It is
> not on a public container registry. You need a free Arista account,
> and sign-up requires a **business email address** — personal
> providers such as Gmail or Yahoo will be rejected. After signing in,
> find the EOS / cEOS lab image download and get the five files listed
> in [§1](#1-understand-the-downloaded-files) below, then follow this
> guide to verify and import them and tag the result as
> `ceos:latest`.

**Target:** Ubuntu Linux host with Docker and, optionally, Containerlab installed  
**Release:** 4.37.1F  
**Image archive:** `cEOS-lab-4.37.1F.tar.xz`

The goal is to import the archive once and give the resulting local Docker image two names:

- `ceos:4.37.1F` — a version-specific reference for reproducible labs.
- `ceos:latest` — a convenient alias for the version you currently want to use.

## 1. Understand the downloaded files

Keep all five files in the same directory, with their original filenames.

| Downloaded file | What it is | What to do with it |
|---|---|---|
| `cEOS-lab-4.37.1F.tar.xz` | XZ-compressed tar archive of the cEOS Linux filesystem. | Verify it, then import it into Docker. |
| `cEOS-lab-4.37.1F.tar.xz.md5sum` | Expected MD5 checksum of the compressed archive. | Use `md5sum -c` to check download integrity. |
| `cEOS-lab-4.37.1F.tar.xz.sha512sum` | Expected SHA-512 checksum of the compressed archive. | Use `sha512sum -c` for a stronger integrity check. |
| `cEOS-lab-4.37.1F.tar.xz.json` | JSON metadata for signature verification, including the signing timestamp. | Retain it with the image and use it when verifying the CMS signature. |
| `cEOS-lab-4.37.1F.tar.xz.cms.pem` | Detached Cryptographic Message Syntax (CMS) digital signature in PEM format. | Use with the JSON metadata and Arista's trusted root CA to authenticate the image. Do not import it into Docker. |

Only the `.tar.xz` archive is imported into Docker.

## 2. Check prerequisites

On your Ubuntu host, change to the directory containing the downloaded files:

```bash
cd ~/Downloads
ls -lh cEOS-lab-4.37.1F.tar.xz*
docker version
df -h .
docker system df
```

If the files are elsewhere, substitute their directory for `~/Downloads`. Ensure Docker's storage location has enough free disk space for the imported, uncompressed filesystem. If your Docker commands require elevated privileges, prefix them with `sudo`.

## 3. Verify the MD5 checksum before extracting or importing

```bash
md5sum -c cEOS-lab-4.37.1F.tar.xz.md5sum
```

Expected output:

```text
cEOS-lab-4.37.1F.tar.xz: OK
```

If the checksum file contains only a hexadecimal hash, rather than the standard hash-and-filename format, calculate the checksum manually and compare the full 32-character value against the supplied value:

```bash
cat cEOS-lab-4.37.1F.tar.xz.md5sum
md5sum cEOS-lab-4.37.1F.tar.xz
```

**If the checksum does not match, STOP.** Confirm that you have the matching checksum for this exact image release, or download the files again from Arista.

### Recommended: also verify SHA-512

```bash
sha512sum -c cEOS-lab-4.37.1F.tar.xz.sha512sum
```

Expect the same `OK` result. If the file contains only a hash, use `cat` and `sha512sum cEOS-lab-4.37.1F.tar.xz` to compare the full 128-character value.

MD5 detects accidental corruption but is not a secure authenticity check. SHA-512 is much stronger, but a checksum alone does not prove the archive came from Arista.

### Optional: authenticate the image using Arista's digital signature

For stronger supply-chain assurance, verify the original compressed archive using Arista's published procedure, the matching `.cms.pem` and `.json` files, and the [Arista root CA](https://pki.arista.com/eos-vmimage-cms/ga-root.crt).

Arista specifies OpenSSL **3.2 or newer** and `jq` for this procedure. Check your versions with `openssl version` and `jq --version` first. If your Ubuntu installation has an older OpenSSL, use a compatible workstation instead of weakening the verification.

```bash
wget https://pki.arista.com/eos-vmimage-cms/ga-root.crt

openssl cms -verify -binary \
  -in cEOS-lab-4.37.1F.tar.xz.cms.pem \
  -inform PEM \
  -content cEOS-lab-4.37.1F.tar.xz \
  -CAfile ga-root.crt \
  -attime "$(jq -r '.[].signingTimestamp' cEOS-lab-4.37.1F.tar.xz.json)" \
  -purpose codesign > /dev/null
```

Expected output: `CMS Verification Successful`. Do not proceed if verification fails.

## 4. Extract and import the image into Docker

**Recommended:** Docker can decompress and import an XZ-compressed filesystem archive directly, so there is no need to create an intermediate tar file.

```bash
docker image import cEOS-lab-4.37.1F.tar.xz ceos:4.37.1F
```

Docker will return a newly created image ID beginning with `sha256:`. This is the Docker image ID, not the MD5 or SHA-512 checksum of the downloaded archive.

### Alternative: explicitly decompress first

If you want to extract the compressed file yourself, use these commands **instead of** the direct import:

```bash
xz -dk cEOS-lab-4.37.1F.tar.xz
ls -lh cEOS-lab-4.37.1F.tar
docker image import cEOS-lab-4.37.1F.tar ceos:4.37.1F
```

The options to `xz -dk` mean decompress and keep the original compressed file. Do not unpack the tar into your host filesystem. After verification, you can delete the intermediate `.tar` to recover space.

Use `docker image import` rather than `docker image load`: the cEOS archive is a root filesystem archive, not a serialized Docker image produced by `docker save`.

## 5. Add the second tag

```bash
docker image tag ceos:4.37.1F ceos:latest
```

Both tags now refer to the same Docker image. Tagging does not create another copy of the image layers. If `ceos:latest` previously pointed to an older release, this command moves the alias to 4.37.1F; the older version remains available if it still has its own tag.

## 6. Verify the Docker image and both tags

List the local cEOS images:

```bash
docker image ls ceos
```

Example expected output (image ID and size will vary):

```text
REPOSITORY   TAG       IMAGE ID       CREATED         SIZE
ceos         4.37.1F   abc123456789   1 minute ago   ...
ceos         latest    abc123456789   1 minute ago   ...
```

Both rows should have the same image ID. To compare the full IDs:

```bash
docker image inspect --format '{{.Id}}' ceos:4.37.1F
docker image inspect --format '{{.Id}}' ceos:latest
```

Confirm the platform and tags together:

```bash
docker image inspect \
  --format 'ID: {{.Id}} | Platform: {{.Os}}/{{.Architecture}} | Tags: {{.RepoTags}}' \
  ceos:4.37.1F
```

On an x86-64 Ubuntu host, the platform should be `linux/amd64` for an amd64 image. Compare both image IDs to confirm that the tags truly reference the same image.

## 7. Optional: confirm EOS boots in Containerlab

A successful Docker import does not by itself prove that EOS can boot. Test a single node using Containerlab.

Create a new file called `ceos-smoke-test.clab.yml` in a dedicated test directory:

```yaml
name: ceos-smoke-test

topology:
  nodes:
    switch1:
      kind: arista_ceos
      image: ceos:4.37.1F
```

Deploy it:

```bash
sudo containerlab deploy -t ceos-smoke-test.clab.yml
docker ps --filter name=clab-ceos-smoke-test-switch1
docker exec -it clab-ceos-smoke-test-switch1 Cli
```

Once the EOS CLI is ready:

```text
show version
exit
```

Confirm that `Software image version` reports `4.37.1F`. If the container is running but the CLI is not immediately ready, allow time for EOS startup before retrying. When finished, remove only this test lab:

```bash
sudo containerlab destroy -t ceos-smoke-test.clab.yml
```

This does not remove the imported Docker image.

For normal labs, use `image: ceos:4.37.1F` to pin the release, or `image: ceos:latest` to use your current local alias. Docker does not automatically advance the `latest` tag when a new cEOS release becomes available.

## Quick reference

Run in the download directory, and proceed to each step only after the previous command succeeds:

```bash
md5sum -c cEOS-lab-4.37.1F.tar.xz.md5sum
sha512sum -c cEOS-lab-4.37.1F.tar.xz.sha512sum
docker image import cEOS-lab-4.37.1F.tar.xz ceos:4.37.1F
docker image tag ceos:4.37.1F ceos:latest
docker image ls ceos
docker image inspect --format '{{.Id}}' ceos:4.37.1F ceos:latest
```

## References

- [Containerlab: Arista cEOS](https://containerlab.dev/manual/kinds/ceos/)
- [Docker: image import](https://docs.docker.com/reference/cli/docker/image/import/)
- [Docker: image tag](https://docs.docker.com/reference/cli/docker/image/tag/)
- [Docker: image inspect](https://docs.docker.com/reference/cli/docker/image/inspect/)
- [Arista: verifying signatures for downloaded EOS VM images (Enterprise WAN Router Configuration Guide, Cloud Deployment)](https://www.arista.com/assets/data/pdf/user-manual/CloudEOS_vEOS_Router_Config_Guide.pdf#page=127)

*The commands and expected results are a runbook; the actual archive and companion files have not been supplied for execution or verification.*
