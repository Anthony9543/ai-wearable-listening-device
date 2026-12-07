# AI wearable listening device

The XIAO ESP32-S3 Sense records to microSD. The Windows intake verifies segments, commits the audio and metadata locally, and then acknowledges the upload. A separate worker stitches, transcribes, and optionally labels speakers. The loopback dashboard shows device status, recordings, and transcripts.

## Development

Start with the [development workflow](DEVELOPMENT.md) for project status and agent handoffs.

## Layout

- [Resume development](DEVELOPMENT.md) covers the architecture, verified checkpoint, and deployment gates.
- [PC services and setup](outputs/README.md) covers the intake, wire contract, worker, dashboard, and offline speaker labeling.
- [Firmware](outputs/firmware/README.md) contains the secure synthetic and status-capable sketches, their example headers, and the local provisioning script.
- [Dashboard UI](outputs/dashboard-ui/) contains the browser assets served by the PC dashboard.
- `work/` holds local runtime data and a few checked-in Windows bench helpers. Recordings, model downloads, credentials, and generated builds stay in ignored paths.

## Recreate private configuration

1. Create `work/wearable-private/` on the PC and restrict access to the account running the intake and any required Windows system administrators. Choose the PC's reserved LAN IP and a unique device ID.
2. Generate a local self-signed certificate with that IP in its subject alternative name and save the two files as `server-cert.pem` and `server-key.pem` in the private directory. Generate 32 random bytes for each device key and encode them as 64 hex characters. Save the key map as `hmac-keys.json`, a JSON object mapping each device ID to its own hex key.
3. Use [Prepare-Config.ps1](outputs/firmware/Prepare-Config.ps1) with the chosen IP, device ID, and 2.4 GHz SSID. It prompts locally for the Wi-Fi password, computes the certificate pin, and writes a private sketch copy. Each sketch's `Config.example.h` lists the fields for a manual configuration. A real `Config.h` and any binaries compiled from it contain credentials.
4. Follow the [firmware setup](outputs/firmware/README.md) to start the TLS/HMAC intake. Optional [speaker enrollment](outputs/README.md#local-speaker-labeling) creates a private voiceprint from local WAVs on the target PC.
