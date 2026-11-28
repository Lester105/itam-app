<h1 align="center">🖥️ IT Asset Management (ITAM) App</h1>

<p align="center">
  <a href="https://flask.palletsprojects.com/"><img src="https://img.shields.io/badge/Flask-3.x-000000?logo=flask&logoColor=white" alt="Flask"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.x-blue?logo=python" alt="Python"></a>
  <a href="https://www.sqlite.org/"><img src="https://img.shields.io/badge/SQLite-Database-003B57?logo=sqlite&logoColor=white" alt="SQLite"></a>
  <img src="https://img.shields.io/badge/status-active-brightgreen" alt="Status">
</p>

<p align="center">
  A lightweight <b>IT Asset Management</b> web application built with Flask and SQLite. Designed for IT support specialists to track hardware inventory, manage asset details, and monitor POD (Point of Deployment) assignments from a centralized dashboard.
</p>

## 📌 What It Does

- **Asset Inventory** – View a comprehensive list of all IT assets in the organization.
- **Asset Details** – Drill down into individual records to view specifications, serial numbers, and current status.
- **Asset Management** – Add and update asset information through clean, validated web forms.
- **POD Tracking** – Track deployment and assignment of assets to specific points/locations.
- **CSV Bulk Import** – Includes a dedicated `import_csv.py` script and `assets.csv` template to quickly populate the database from existing spreadsheets.
- **SQLite Backend** – A portable, serverless database (`assets.db`) that requires zero configuration.

## 🛠️ Tech Stack

| Layer | Tool / Framework |
|---|---|
| **Backend** | Python, Flask |
| **Database** | SQLite (`assets.db`, `schema.sql`) |
| **Frontend** | HTML5, Jinja2 Templates (`base.html`, `assets.html`, `asset_detail.html`, `asset_form.html`) |
| **Styling** | Custom CSS (`static/` folder) |
| **Data Import** | Python script (`import_csv.py`) |

## 🚀 Getting Started

### Prerequisites

```bash
pip install flask
