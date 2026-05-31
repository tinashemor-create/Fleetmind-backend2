"""
FleetMind AI — Backend Server
==============================
Receives GPS pings from driver phones, stores location history,
and exposes endpoints for the dashboard to read live positions.

SETUP:
    pip install fastapi uvicorn sqlalchemy psycopg2-binary python-dotenv

RUN (development):
    uvicorn main:app --reload --port 8000

RUN (production on Railway/Render):
    uvicorn main:app --host 0.0.0.0 --port $PORT
"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
from datetime import datetime
import os
import json

# ─── In-memory store (replace with PostgreSQL in production) ──────────────────
# For your first pilot, this works perfectly.
# When you have paying customers, swap to the PostgreSQL version below.

location_store: dict[str, list] = {}   # truck_id -> list of pings
latest_location: dict[str, dict] = {}  # truck_id -> most recent ping
delivery_log: list = []                # completed deliveries

# ─── App Setup ────────────────────────────────────────────────────────────────
app = FastAPI(
    title="FleetMind API",
    description="Real-time fleet tracking backend",
    version="1.0.0"
)

# Allow requests from driver phones and your dashboard
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Lock this down to your domain in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Models ───────────────────────────────────────────────────────────────────

class LocationPing(BaseModel):
    truck_id: str
    driver_name: str
    latitude: float
    longitude: float
    accuracy: float
    speed: Optional[float] = 0.0
    heading: Optional[float] = None
    timestamp: str
    ping_count: Optional[int] = 0

class DeliveryComplete(BaseModel):
    delivery_id: str
    truck_id: str
    driver_name: str
    completed_at: str

class DeliveryAssign(BaseModel):
    truck_id: str
    deliveries: list[dict]

# ─── Routes ───────────────────────────────────────────────────────────────────

@app.get("/")
def root():
    return {
        "service": "FleetMind API",
        "status": "online",
        "version": "1.0.0",
        "active_trucks": len(latest_location),
        "total_pings_today": sum(len(v) for v in location_store.values())
    }


@app.post("/api/location")
def receive_location(ping: LocationPing):
    """
    Called every 30 seconds by each driver's phone.
    Stores the ping and updates the latest known position.
    """
    truck_id = ping.truck_id.upper().strip()

    ping_data = {
        "truck_id": truck_id,
        "driver_name": ping.driver_name,
        "latitude": ping.latitude,
        "longitude": ping.longitude,
        "accuracy": ping.accuracy,
        "speed": ping.speed,
        "heading": ping.heading,
        "timestamp": ping.timestamp,
        "received_at": datetime.utcnow().isoformat(),
    }

    # Store in history (keep last 500 pings per truck)
    if truck_id not in location_store:
        location_store[truck_id] = []
    location_store[truck_id].append(ping_data)
    if len(location_store[truck_id]) > 500:
        location_store[truck_id] = location_store[truck_id][-500:]

    # Update latest position
    latest_location[truck_id] = ping_data

    print(f"[{datetime.utcnow().strftime('%H:%M:%S')}] 📍 {truck_id} | {ping.driver_name} | {ping.latitude:.5f}, {ping.longitude:.5f} | {ping.speed or 0:.1f} km/h")

    return {"status": "ok", "truck_id": truck_id}


@app.get("/api/fleet/live")
def get_live_fleet():
    """
    Returns the latest position of all active trucks.
    Called by the dashboard every 10 seconds.
    """
    if not latest_location:
        return {"trucks": [], "count": 0}

    trucks = []
    for truck_id, data in latest_location.items():
        # Mark as stale if no ping in 5 minutes
        try:
            last_seen = datetime.fromisoformat(data["received_at"])
            seconds_ago = (datetime.utcnow() - last_seen).total_seconds()
            status = "active" if seconds_ago < 300 else "stale"
        except:
            status = "unknown"
            seconds_ago = 0

        trucks.append({
            **data,
            "connection_status": status,
            "seconds_since_ping": round(seconds_ago),
        })

    return {
        "trucks": trucks,
        "count": len(trucks),
        "fetched_at": datetime.utcnow().isoformat()
    }


@app.get("/api/fleet/{truck_id}")
def get_truck(truck_id: str):
    """Get latest position + recent history for a specific truck."""
    truck_id = truck_id.upper().strip()

    if truck_id not in latest_location:
        raise HTTPException(status_code=404, detail=f"Truck {truck_id} not found or not yet active")

    history = location_store.get(truck_id, [])

    return {
        "latest": latest_location[truck_id],
        "history": history[-50:],  # Last 50 pings = ~25 minutes of movement
        "total_pings": len(history),
    }


@app.get("/api/fleet/{truck_id}/route")
def get_truck_route(truck_id: str, limit: int = 100):
    """
    Returns GPS coordinates as a polyline for drawing the truck's
    recent path on the map dashboard.
    """
    truck_id = truck_id.upper().strip()
    history = location_store.get(truck_id, [])

    if not history:
        raise HTTPException(status_code=404, detail="No route data available")

    # Return as [lat, lng] pairs for easy mapping
    route = [
        {"lat": p["latitude"], "lng": p["longitude"], "ts": p["timestamp"]}
        for p in history[-limit:]
    ]

    return {
        "truck_id": truck_id,
        "route": route,
        "point_count": len(route),
    }


@app.post("/api/delivery/complete")
def complete_delivery(data: DeliveryComplete):
    """
    Called when a driver taps 'Mark Done' on their phone.
    Logs the completion with timestamp.
    """
    entry = {
        "delivery_id": data.delivery_id,
        "truck_id": data.truck_id.upper().strip(),
        "driver_name": data.driver_name,
        "completed_at": data.completed_at,
        "logged_at": datetime.utcnow().isoformat(),
    }
    delivery_log.append(entry)

    print(f"[{datetime.utcnow().strftime('%H:%M:%S')}] ✅ Delivery {data.delivery_id} completed by {data.driver_name}")

    return {"status": "logged", "delivery_id": data.delivery_id}


@app.get("/api/deliveries/today")
def get_todays_deliveries():
    """Returns all deliveries completed today."""
    today = datetime.utcnow().date().isoformat()
    todays = [d for d in delivery_log if d["logged_at"].startswith(today)]
    return {
        "date": today,
        "completed": todays,
        "count": len(todays)
    }


@app.delete("/api/fleet/{truck_id}/clear")
def clear_truck_data(truck_id: str):
    """Clear a truck's location history (end of day reset)."""
    truck_id = truck_id.upper().strip()
    location_store.pop(truck_id, None)
    latest_location.pop(truck_id, None)
    return {"status": "cleared", "truck_id": truck_id}


# ─── PostgreSQL Version (upgrade path) ───────────────────────────────────────
"""
When you get your first paying customers, replace the in-memory store above
with this PostgreSQL version for persistence across restarts.

pip install asyncpg databases

DATABASE_URL = os.getenv("DATABASE_URL")  # Set in Railway/Render env vars

CREATE TABLE location_pings (
    id          SERIAL PRIMARY KEY,
    truck_id    VARCHAR(20) NOT NULL,
    driver_name VARCHAR(100),
    latitude    DOUBLE PRECISION NOT NULL,
    longitude   DOUBLE PRECISION NOT NULL,
    accuracy    FLOAT,
    speed       FLOAT,
    heading     FLOAT,
    timestamp   TIMESTAMPTZ,
    received_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_truck_received ON location_pings(truck_id, received_at DESC);

CREATE TABLE delivery_completions (
    id          SERIAL PRIMARY KEY,
    delivery_id VARCHAR(50),
    truck_id    VARCHAR(20),
    driver_name VARCHAR(100),
    completed_at TIMESTAMPTZ,
    logged_at   TIMESTAMPTZ DEFAULT NOW()
);
"""


# ─── Run directly ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)
