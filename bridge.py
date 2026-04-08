from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Optional, Dict
import json
import uvicorn
import os
import asyncio

app = FastAPI()

# --- SECURITY: Allow all origins (CORS) ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- DATA MODELS ---

class BotState(BaseModel):
    timestamp: str
    bot_status: str
    confidence_score: float
    current_price: float
    vwap: Optional[float]
    smt_type: Optional[str] = "NEUTRAL"
    trend_bias: Optional[str] = "NEUTRAL"
    trend_score: float
    atr: float
    spread: float
    news: dict
    active_trade: Optional[dict] = None
    vsa: Optional[dict] = None
    history: List[dict] = []

# --- STATE MANAGEMENT ---

class ConnectionManager:
    def __init__(self):
        self.dashboard_connections: List[WebSocket] = []
        self.bot_connections: List[WebSocket] = []

    async def connect_dashboard(self, websocket: WebSocket):
        await websocket.accept()
        self.dashboard_connections.append(websocket)

    async def connect_bot(self, websocket: WebSocket):
        await websocket.accept()
        self.bot_connections.append(websocket)

    def disconnect_dashboard(self, websocket: WebSocket):
        if websocket in self.dashboard_connections:
            self.dashboard_connections.remove(websocket)

    def disconnect_bot(self, websocket: WebSocket):
        if websocket in self.bot_connections:
            self.bot_connections.remove(websocket)

    async def broadcast_to_dashboards(self, message: str):
        for connection in self.dashboard_connections:
            try:
                await connection.send_text(message)
            except:
                pass

    async def send_to_bots(self, message: str):
        for connection in self.bot_connections:
            try:
                await connection.send_text(message)
            except:
                pass

manager = ConnectionManager()
latest_state = {}

# --- ENDPOINTS ---

@app.get("/")
async def get_dashboard():
    dashboard_path = os.path.join(os.getcwd(), "dashboard.html")
    if os.path.exists(dashboard_path):
        return FileResponse(dashboard_path)
    return HTMLResponse("<h1>Dashboard file not found.</h1>")

@app.post("/update")
async def update_bot_state(state: BotState):
    global latest_state
    latest_state = state.model_dump()
    await manager.broadcast_to_dashboards(json.dumps(latest_state))
    return {"status": "success"}

@app.websocket("/ws")
async def dashboard_ws_endpoint(websocket: WebSocket):
    """
    WebSocket endpoint for Dashboards.
    Listens for commands and broadcasts to Bots.
    """
    await manager.connect_dashboard(websocket)
    if latest_state:
        await websocket.send_text(json.dumps(latest_state))
    try:
        while True:
            data = await websocket.receive_text()
            # Command from Dashboard (e.g. {"command": "STOP"})
            try:
                cmd_data = json.loads(data)
                if "command" in cmd_data:
                    print(f"\033[93m[CMD] Received command from dashboard: {cmd_data['command']}\033[0m")
                    await manager.send_to_bots(data)
            except:
                pass
    except WebSocketDisconnect:
        manager.disconnect_dashboard(websocket)

@app.websocket("/bot-ws")
async def bot_ws_endpoint(websocket: WebSocket):
    """
    WebSocket endpoint for the Python Bot to receive commands.
    """
    await manager.connect_bot(websocket)
    try:
        while True:
            await websocket.receive_text() # Just keeping connection alive
    except WebSocketDisconnect:
        manager.disconnect_bot(websocket)

if __name__ == "__main__":
    print("\n\033[94m>>> Institutional Alpha Terminal Bridge Starting...\033[0m")
    print("\033[92m[INFO] Dashboard: http://localhost:8000\033[0m")
    print("\033[92m[INFO] Bot Gateway: ws://localhost:8000/bot-ws\033[0m\n")
    uvicorn.run(app, host="0.0.0.0", port=8000)
