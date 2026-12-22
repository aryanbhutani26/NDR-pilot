from app.api.eval_routes import router as eval_router
from app.api.ops_routes import auth_router as ops_auth_router
from app.api.ops_routes import router as ops_router

__all__ = ["eval_router", "ops_auth_router", "ops_router"]
