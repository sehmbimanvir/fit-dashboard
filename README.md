<p align="center">
  <img src="src/assets/app-icon.svg" alt="FIT Dashboard" width="80" />
</p>

<h1 align="center">FIT Dashboard</h1>

<p align="center">
  <a href="https://github.com/sehmbimanvir/fit-dashboard">
    <img src="https://img.shields.io/badge/Repository-Forked-111?style=for-the-badge&logo=github&logoColor=white" alt="GitHub Repository" height="48"/>
  </a>
</p>

<p align="center">A high-performance activity analytics dashboard for Garmin & Apple Watch FIT files. Deployable as a Docker web application or run locally in a development environment. Built with Python (FastAPI), DuckDB, and React.</p>

---

> [!IMPORTANT]
> Garmin is a registered trademark of Garmin Ltd. or its subsidiaries. This project is an independent, open-source tool and is not affiliated with, endorsed by, sponsored by, or approved by Garmin Ltd.

## Contents

- [Features](#features)
- [Getting Started](#getting-started)
  - [Development Environment](#development-environment)
  - [Docker Deployment (Self-hosted)](#docker-deployment-self-hosted)
- [Getting FIT Files](#getting-fit-files)
- [Usage](#usage)
- [Export Formats](#export-formats)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [API Reference](#api-reference)
- [Configuration](#configuration)
- [Security](#security)
- [Acknowledgements](#acknowledgements)
- [License](#license)

---

## Features

- **FIT File Parsing**: Built-in Python parser using the `fitparse` library. Extract standard and manufacturer-specific telemetry metrics (e.g. cadence, vertical oscillation, stride length) automatically.
- **High-Performance Storage**: DuckDB-powered embedded database with automatic downsampling for blazing-fast time-series and analytical queries.
- **Interactive Telemetry Charts**: ECharts-powered visualizations of speed, heart rate, cadence, altitude, power, and temperature. Zoom and pan are synchronized across charts with a Ctrl+scroll lock to prevent page scrolling.
- **Activity Map**: Interactive MapLibre GL map with path color gradients by selected metric (speed, HR, cadence, altitude, power, temperature, or time). All labels are dynamically localized to display in English only (stripping out foreign script overlays).
- **Overview Dashboard**: Aggregate statistics across your history, including total distance, total duration, activity count, and explored location heatmap.
- **Advanced Filtering**: Collapsible filters for sport types, date range, duration range, and full-text search.
- **Bulk Operations**: Export filtered activities as CSV, JSON, GPX, or KML, or delete them in batch with safe inline confirmation dialogs.
- **Password Protection**: Secure onboarding flow and login screens using Argon2 password hashing.
- **Dark & Light Themes**: Modern glassmorphism UI with theme toggling.
- **Responsive Layout**: Designed to look great on desktop monitors and tablets.

---

## Getting Started

### Development Environment

To run the application locally for development:

#### 1. Backend (FastAPI)
Make sure you have Python 3.10+ installed.
```bash
# Navigate to project root
cd fit-dashboard

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r backend/requirements.txt

# Start the uvicorn API server
python backend/main.py
```
The backend server will run at `http://localhost:8080`.

#### 2. Frontend (React + Vite)
Make sure you have Node.js 18+ installed.
```bash
# In another terminal window (from project root)
npm install

# Start Vite developer server
npm run dev
```
The frontend application will start at `http://localhost:5173`. Open this URL in your web browser.

---

### Docker Deployment (Self-hosted)

You can build and deploy the complete application locally using Docker Compose:

```bash
# Navigate to docker folder
cd docker

# Build and start the services
docker compose -f docker-compose-build.yml up --build -d
```
The application will be served at `http://localhost:8088` through an Nginx proxy.

#### Data Persistence
All persistent data (DuckDB database, raw FIT files) is stored inside the docker volume mapped to `/data` in the container.

---

## Getting FIT Files

### Garmin Connect
1. Visit the [Garmin Account Data Management Portal](https://www.garmin.com/en-US/account/datamanagement/exportdata/).
2. Request a data export.
3. Download and extract the zip archive once received.
4. Locate your FIT files under the `DI_CONNECT/DI-Connect-Fitness-Uploaded-Files` directory and import them into the dashboard.

### Apple Watch
Exporters like *HealthFit* or *RunGap* on iOS can export your Apple Watch activities directly to `.fit` files. Once exported, transfer them to your computer and drag-and-drop them into the dashboard import zone.

---

## Tech Stack

### Backend
- **FastAPI**: Modern, fast web framework for building APIs with Python.
- **Uvicorn**: Lightning-fast ASGI server implementation.
- **DuckDB**: Embedded analytical database engine optimized for time-series queries.
- **fitparse**: Python library for decoding Garmin FIT files.
- **Argon2**: High-security password hashing.
- **Reverse Geocoder**: Offline reverse geocoding to retrieve locations from GPS coordinates.

### Frontend
- **React 18 & TypeScript**: UI framework and type safety.
- **Vite**: Super-fast bundler and dev server.
- **Zustand**: Clean state management.
- **ECharts**: High-performance charting library.
- **MapLibre GL**: Vector map rendering.
- **Vanilla CSS**: Custom premium styling with full CSS variables support.

---

## Project Structure

```
fit-dashboard/
├── backend/                   # Python Backend
│   ├── database.py            # DuckDB connection & schema
│   ├── main.py                # FastAPI endpoints & server entry
│   ├── parser.py              # fitparse parser & data converters
│   └── requirements.txt       # Python dependencies
│
├── src/                       # React Frontend
│   ├── components/            # UI components (Charts, Maps, Settings)
│   ├── lib/                   # API clients and file exporters
│   ├── stores/                # State management (Zustand)
│   ├── styles.css             # Main styling system
│   └── App.tsx                # Frontend entrypoint
│
├── docker/                    # Deployment configs
│   ├── Dockerfile             # Multi-stage Docker build
│   ├── docker-compose.yml     # Container setup
│   └── nginx.conf             # Nginx reverse proxy routing
│
├── scripts/                   # Utility scripts
└── package.json               # Node.js dependencies
```

---

## API Reference

All requests must include the `X-Session` header (after onboarding/unlocking).

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/status` | Server and onboarding status |
| `POST` | `/api/onboard` | Set initial username & password |
| `POST` | `/api/unlock` | Verify password and get session |
| `POST` | `/api/logout` | End current session |
| `POST` | `/api/import-fit` | Upload & import FIT file (multipart) |
| `GET` | `/api/activities` | List all activity metadata |
| `GET` | `/api/overview` | Fetch cumulative dashboard statistics |
| `GET` | `/api/records/:id` | Get telemetry data points for an activity |
| `PATCH` | `/api/activities/:id` | Edit activity name |
| `DELETE` | `/api/activities/:id` | Delete activity records |

---

## License

This project is licensed under the [GNU Affero General Public License v3.0](LICENSE).
