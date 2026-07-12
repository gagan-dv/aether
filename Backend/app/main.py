from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.auth import router as auth_router

app = FastAPI(
    title="Aether Backend API",
    description="GPU sharing platform core authentication and scheduling engine",
    version="1.0.0"
)

# Enable CORS so Electron and local web clients can connect
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # In production, specify actual Electron schemes or domains
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register routes
app.include_router(auth_router)

@app.get("/api/status")
def get_status():
    """
    Simple status check endpoint.
    """
    return {
        "status": "healthy",
        "service": "Aether Backend",
        "phase": 1
    }

if __name__ == "__main__":
    import uvicorn
    from app.config import settings
    uvicorn.run("app.main:app", host=settings.HOST, port=settings.PORT, reload=True)
