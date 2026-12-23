# SOS Mesh Simulation (The ONE Simulator)

This directory tracks only the **custom ResQNet files** for [The ONE (Opportunistic Network Environment) Simulator](https://github.com/akeranen/the-one). The cloned simulator itself (`sos-mesh-research/sim/`) is ignored via `.gitignore` to avoid committing a nested Git repository.

## Tracked Files

- [`SosMeshRouter.java`](SosMeshRouter.java) — custom `ActiveRouter` implementing hop-bounded epidemic forwarding (`!delivered && hop_count < ttl`, `ttl = 10`).
- [`sos_mesh_settings.txt`](sos_mesh_settings.txt) — Helsinki scenario config (100 pedestrians at 30 m / 5 MB, 10 vehicles at 100 m / 50 MB, `250k` transmit speed, 60–120 s message interval, 43,200 s / 12 h duration).
- `reports/` — saved simulation outputs from the latest local run.

> **Note:** The current `reports/default_sos_mesh_scenario_MessageStatsReport.txt` came from a partial run that stopped at `sim_time: 6365.0` (out of `43200`). Re-run in batch mode (below) for full 12-hour results. Also note that `SosMeshRouter.java` checks the `delivered` message property, though it does not currently set `delivered = true` or simulate the Android app's 60 s per-MAC cooldown.

---

## Prerequisites

- **Git**
- **JDK** (`javac` and `java` available on `PATH`)

---

## Setup Instructions

### 1. Clone The ONE simulator into `sos-mesh-research/sim`

From the repository root (`ResQNet/`):

```bash
git clone https://github.com/akeranen/the-one.git sos-mesh-research/sim
```

Tested against upstream commit `c973bfb`:

```bash
git -C sos-mesh-research/sim checkout c973bfb
```

### 2. Copy the custom router and settings into `sim/`

**Windows (PowerShell):**

```powershell
Copy-Item sos-mesh-research\SosMeshRouter.java sos-mesh-research\sim\src\routing\SosMeshRouter.java -Force
Copy-Item sos-mesh-research\sos_mesh_settings.txt sos-mesh-research\sim\sos_mesh_settings.txt -Force
```

**Linux / macOS (Bash):**

```bash
cp sos-mesh-research/SosMeshRouter.java sos-mesh-research/sim/src/routing/SosMeshRouter.java
cp sos-mesh-research/sos_mesh_settings.txt sos-mesh-research/sim/sos_mesh_settings.txt
```

### 3. Compile The ONE simulator

**Windows:**

```powershell
cd sos-mesh-research\sim
.\compile.bat
```

**Linux / macOS:**

```bash
cd sos-mesh-research/sim
chmod +x compile.sh one.sh
./compile.sh
```

### 4. Run the simulation

**Interactive 2D GUI** (loads the Helsinki map underlay from `default_settings.txt`, overridden by `sos_mesh_settings.txt`):

- Windows: `.\one.bat default_settings.txt sos_mesh_settings.txt`
- Linux / macOS: `./one.sh default_settings.txt sos_mesh_settings.txt`

**Headless batch mode** (faster, runs the full 12 h simulation):

- Windows: `.\one.bat -b 1 default_settings.txt sos_mesh_settings.txt`
- Linux / macOS: `./one.sh -b 1 default_settings.txt sos_mesh_settings.txt`

Outputs are written to `sos-mesh-research/sim/reports/`. Copy updated reports back to `sos-mesh-research/reports/` if you want to commit them.
