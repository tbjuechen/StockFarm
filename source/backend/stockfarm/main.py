"""StockFarm API entry point."""

from asyncio import to_thread
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .storage.backends.sqlite import initialize_databases


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Wait for every database before accepting requests or starting collectors.
    await to_thread(initialize_databases)
    yield


app = FastAPI(title="StockFarm", version="0.1.0", lifespan=lifespan)


@app.get("/api/health")
async def health():
    """Confirm the API completed startup."""
    return {"status": "ok"}
