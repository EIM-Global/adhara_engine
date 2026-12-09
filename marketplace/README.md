# Selling Adhara Engine on AWS Marketplace and Google Cloud Marketplace

Adhara Engine is listed on both marketplaces as a **single-VM product**: a
machine image with Docker and every engine container already inside it. A
buyer launches it from the marketplace and opens a URL. The first visitor
enters a one-time **setup code** and gets the admin token. No SSH, no
downloads at boot, and no shared passwords.

```
marketplace/
├── common/                 Used by both clouds
│   ├── install.sh            Build time: Docker, OS hardening, engine source, all images pre-pulled/built
│   ├── firstboot.sh          Every boot: per-instance secrets (first boot), IP/domain, start, migrate
│   ├── adhara-engine.service systemd unit that runs firstboot.sh
│   ├── smoke-test.sh         Build time: boots the engine in the build VM and checks it end to end
│   ├── cleanup.sh            Build time: removes keys, secrets, logs, history before the snapshot
│   ├── adhara-info.sh        `sudo adhara-info` on the VM: URL, setup code, useful commands
│   └── motd.sh               Login banner
├── aws/
│   ├── adhara-engine.pkr.hcl  Packer → AMI
│   └── cloudformation.yaml    Optional "CloudFormation" delivery option
└── gcp/
    ├── adhara-engine.pkr.hcl  Packer → GCE image (with the Marketplace license)
    └── terraform/             Deployment module the Marketplace deploy form runs
```

---

## 1. How a buyer's instance works

1. The buyer launches the AMI or image, from the marketplace console, the
   CloudFormation template or the Terraform module.
2. `adhara-engine.service` runs `/usr/local/sbin/adhara-firstboot`, which:
   - generates per-instance secrets (database password, engine secret key,
     MinIO keys, …) into `/opt/adhara-engine/.env` (mode 600). Nothing secret
     is baked into the image.
   - sets the **setup code**. Only its SHA-256 goes into `.env`. The plain code
     is kept in `/root/adhara-setup-code`.

     | Cloud | Setup code | Where the buyer finds it |
     |-------|-----------|---------------------------|
     | AWS   | The **EC2 instance ID** (`i-0abc…`) | EC2 console, or the CloudFormation `SetupCode` output |
     | GCP   | Random, from the `adhara-setup-code` instance metadata set by Terraform | Deployment page output `setup_code` |
     | Other | Random | `sudo adhara-info` on the VM |

   - points the platform domain at `<public-ip>.sslip.io`, so apps get working
     hostnames with no DNS setup. A domain the buyer supplies replaces this.
   - starts the containers, applies database migrations and waits for health.
3. The buyer opens `http://<ip>`. The sign-in page shows **"Set up this
   engine"**. They enter the setup code and receive their platform-admin API
   token once, then the setup wizard opens. The code works only once and wrong
   guesses are rate-limited (10 per 15 minutes).
4. On later boots firstboot only refreshes the IP and domain (a stopped and
   started instance can get a new IP) and starts the engine. Secrets and data
   stay as they are.

Optional settings, read on every boot:

| Setting | AWS (user data → `/etc/adhara/config`) | GCP (instance metadata) |
|---------|-----------------------------------------|-------------------------|
| Domain apps are served under | `PLATFORM_DOMAIN=apps.example.com` | `platform-domain` |
| Let's Encrypt email | `ACME_EMAIL=ops@example.com` | `acme-email` |
| Host paths allowed for local storage mounts | `STORAGE_HOST_ROOTS=/data` | `storage-host-roots` |

The CloudFormation template and Terraform module expose the first two as
fields.

---

## 2. What you have to do (accounts, legal, listing)

Only you can do these steps. The code does not need them, but the listing does.

### Both marketplaces
- [ ] **Decide on pricing**. On AWS the pricing model **cannot be changed after
      the listing is published** (you would need a new listing).
      - *Free* or *BYOL*: no billing integration. BYOL needs a way to sell and
        check licenses outside the marketplace, which the engine does not have
        today.
      - *Hourly / per vCPU (AWS)* and *usage-based VM license (GCP)*: the cloud
        bills the buyer for every hour the VM runs, with no code needed. This
        is the simplest paid option and the one these images support as-is.
      - *Annual* (AWS) or *subscription* (GCP): also needs no code for a
        single-VM product.
      - Contract or per-seat pricing would need the AWS Marketplace Metering /
        Entitlement API or GCP Procurement API. That is **not built**.
- [ ] **EULA**. The source is under Business Source License 1.1, which limits
      "Production Deployment" in competing products. Decide what buyers may do:
      either use the AWS *Standard Contract for AWS Marketplace* / Google's
      standard terms plus a commercial EULA, or attach your own. Have a lawyer
      review it. The BSL wording alone is unlikely to be clear enough for
      enterprise buyers.
- [ ] **Support**: a support email or URL and a response-time statement.
- [ ] **Listing assets**: logo, short and long description, highlights,
      screenshots, an architecture or usage text (you can reuse section 1),
      and links to docs.

### AWS Marketplace
- [ ] Register as a seller in the **AWS Marketplace Management Portal** using
      the AWS account that will own the product. Complete the public profile,
      tax interview (W-9 / W-8) and a US bank account (or a supported
      alternative) for paid products. Paid products also need KYC/verification.
- [ ] Create an **IAM role for AMI ingestion** that AWS Marketplace can assume,
      with the managed policy `AWSMarketplaceAmiIngestion`. The portal asks for
      its ARN when you add a version.
- [ ] Create the product: *Server product → Amazon Machine Image*. Add a version
      with the AMI ID from the build (section 3). Optionally add a *CloudFormation
      template* delivery option using `aws/cloudformation.yaml`, uploaded to S3.
- [ ] Usage instructions to paste into the version (edit to taste):
      > Open the URL shown for the instance (`http://<public IP>`), wait 2–3
      > minutes after launch, and enter the **instance ID** as the setup code.
      > Save the admin API token it shows. SSH user: `ubuntu`. On the instance,
      > `sudo adhara-info` prints the URL and status. Ports: 80/443 (web), 22
      > (optional, SSH). For HTTPS, point a domain and a wildcard record at the
      > instance and set it in the engine's setup wizard (`/setup`), or run
      > `sudo /opt/adhara-engine/scripts/adhara-secure.sh`.
- [ ] Submit the version. AWS scans the AMI and test-launches it. Then submit
      the listing for review (limited/private first, then public).

### Google Cloud Marketplace
- [ ] Join **Google Cloud Partner Advantage** (Build engagement) and get access
      to **Producer Portal**, using a dedicated *partner project* for the images.
- [ ] Payments profile and agreement (paid products), and the Marketplace
      vendor agreement.
- [ ] In Producer Portal create a **Virtual machine** product. Under *Technical
      integration* Google issues the **license** for the product, with a URI
      such as `projects/<partner-project>/global/licenses/<name>`. Pass it to the
      Packer build so it is attached to the image (see section 3). Enable
      *Marketplace-owned images* if Producer Portal offers it.
- [ ] Deployment package: choose *Terraform*. Upload `gcp/terraform/` (zip) or
      point at a repo, after setting `source_image` and the image list in
      `metadata.display.yaml` to your published image, and setting
      `provider_meta` in `versions.tf` to the module name Producer Portal gives.
      Regenerate the metadata if variables change:
      `cft blueprint metadata -p marketplace/gcp/terraform -d`.
- [ ] Pricing (usage-based per vCPU/core-hour, flat, or free), then submit
      for review.

---

## 3. Building the images

Prerequisites: [Packer](https://developer.hashicorp.com/packer) ≥ 1.10 and
cloud credentials. Builds use the **committed** source (`git archive HEAD`), so
commit before you build. Every build boots the engine inside the build VM and
runs `smoke-test.sh`. A build fails rather than produce a broken image.

### AWS
```bash
cd marketplace/aws
packer init .
# Uses the default AWS credential chain. Build in the region you'll ingest from.
packer build -var version=1.0.0 .                     # x86_64
packer build -var version=1.0.0 -var arch=arm64 .     # optional Graviton image
cat build/manifest.json                               # → AMI ID
```
The AMI is HVM, EBS-backed, IMDSv2-only (`imds_support = v2.0`), with an
unencrypted gp3 root. AWS Marketplace has historically rejected AMIs with
encrypted snapshots, so the image stays unencrypted and the CloudFormation
template encrypts the buyer's volume instead. If your default VPC has no public subnet, pass `-var subnet_id=…`.

### GCP
```bash
cd marketplace/gcp
packer init .
gcloud auth application-default login     # or GOOGLE_APPLICATION_CREDENTIALS
packer build -var project_id=MY-PARTNER-PROJECT -var version=1.0.0 \
  -var 'licenses=["projects/MY-PARTNER-PROJECT/global/licenses/adhara-engine"]' .
```
Images go into the family `adhara-engine-amd64` (or `-arm64`). The license
can't be added to an image after it is created, so test builds without it
must be rebuilt for the listing.

Then make the image public, or share it with the marketplace's service
accounts as Producer Portal instructs.

### Releasing a new version
1. Commit and tag (`git tag v1.1.0`), then build both images with
   `-var version=1.1.0`.
2. AWS: add a version in the Management Portal with the new AMI ID.
3. GCP: add the image to `metadata.display.yaml` (`enumValueLabels`, newest
   first) and `source_image`, bump the module version, and upload it.

Existing buyers keep their data on their own disk. Upgrading an instance in
place is the same as for any install (`git pull`/new source, then
`docker compose up -d --build` and migrations). A one-command in-place upgrade
for marketplace instances is a good next feature.

---

## 4. Testing before you submit

- **AWS**: launch the AMI with `aws/cloudformation.yaml` in a test account
  (CloudFormation console → upload the template → pick the AMI). Check that the
  `Url` output loads and the instance ID works as the setup code. Deploy a
  sample app and open its `*.sslip.io` hostname. Then run the AMI self-service
  scan from the Management Portal (*Assets → AMI → scan*) before submitting.
- **GCP**: `cd gcp/terraform/examples/simple && terraform init && terraform
  apply -var project_id=…`, then `terraform output -raw setup_code`. Check the
  same things. `gcloud compute instances get-guest-attributes <vm> --zone … --query-path=adhara/`
  shows the URL and status written by first boot.
- Lint: `cfn-lint aws/cloudformation.yaml`, `packer validate` in each folder,
  and `terraform validate` in `gcp/terraform`.

---

## 5. Security checklist

| Requirement | Where it's handled |
|-------------|--------------------|
| No SSH keys, passwords, secrets or shell history in the image | `cleanup.sh` (removes `authorized_keys`, host keys, `.env`, setup code, histories, logs, cloud-init state) |
| Password SSH and root password login disabled | `install.sh` (sshd drop-in), `passwd -l root` |
| Unique secrets per instance | `firstboot.sh` generates them on first boot |
| No default admin password | One-time setup code: instance ID (AWS) or a random value (GCP); only its hash is stored |
| OS patched at build time; security updates on | `install.sh` (full upgrade + unattended-upgrades) |
| IMDSv2 only (AWS) | Packer `imds_support = v2.0`; template sets `HttpTokens: required` |
| SSH closed unless asked for | CloudFormation `SshAccessCidr` empty by default; Terraform `enable_tcp_22 = false` |
| Encrypted disks | CloudFormation encrypts the root volume; GCP disks are encrypted by default |
| Image works offline at first boot | All images are pulled or built during the image build |

Before each submission, scan the image for CVEs (the AWS self-service scan, or
`trivy` on the build VM). Some images use `latest` tags (logto, minio, alloy,
grafana, docker-socket-proxy). Pin them in `docker-compose.yml` for repeatable
builds.

---

## 6. Not verified yet

The official AWS and Google docs could not be read while this was being
prepared, so the requirements came from search summaries. Check these against
the current docs:

- AWS: the encrypted-snapshot rule for AMI ingestion, whether the CloudFormation `ImageId` parameter must use an SSM type, the
  allowed instance-type list, and whether AMIs from other source regions are
  accepted.
- GCP: the exact `metadata.display.yaml` schema (generate it with the CFT CLI
  and compare), required variable and output names, and `provider_meta` naming.
- The Terraform module has not been run (`terraform validate` could not
  download providers in the environment it was written in). The CloudFormation
  template passes `cfn-lint`, and both Packer templates pass `packer validate`.
- Neither image has been built in a real cloud account yet. The install,
  first-boot, smoke-test and cleanup scripts were tested in a container and on a
  Docker host.
