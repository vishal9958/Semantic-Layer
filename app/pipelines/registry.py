"""
Pipeline registry — auto-discovers all pipeline modules in this package.

Each module must expose:
  metadata() -> dict   — static description of the pipeline (KPIs, tables, grain options)
  run(session_id, selected_kpis, selected_dimensions, params) -> dict   — execution entry point

The registry loads all modules at startup. No manual registration needed — just drop a
new .py file in this directory following the interface and it will be discovered.
"""
import importlib
import pkgutil
import logging
from typing import Dict, Optional

logger = logging.getLogger(__name__)

# pipeline_key -> metadata dict
_registry: Dict[str, dict] = {}
# pipeline_key -> module reference
_modules: Dict[str, object] = {}


def _load_all():
    """Scan this package and import every module that exposes metadata()."""
    import app.pipelines as _pkg
    for finder, module_name, is_pkg in pkgutil.iter_modules(_pkg.__path__):
        if module_name in ("registry",):
            continue
        full_name = f"app.pipelines.{module_name}"
        try:
            mod = importlib.import_module(full_name)
            if not hasattr(mod, "metadata"):
                continue
            meta = mod.metadata()
            key = meta.get("pipeline_key") or module_name
            _registry[key] = meta
            _modules[key] = mod
            logger.info(f"Pipeline registered: {key} — {meta.get('name')}")
        except Exception as e:
            logger.warning(f"Failed to load pipeline module {full_name}: {e}")


def list_registered() -> list:
    """Return all registered pipeline metadata dicts."""
    return list(_registry.values())


def get(pipeline_key: str) -> Optional[dict]:
    """Return metadata for a specific pipeline key, or None if not found."""
    return _registry.get(pipeline_key)


def get_module(pipeline_key: str):
    """Return the module for a pipeline key (to call run())."""
    return _modules.get(pipeline_key)


def reload():
    """Re-scan all pipeline modules (useful after hot-adding a new file)."""
    _registry.clear()
    _modules.clear()
    _load_all()


# Auto-load at import time
_load_all()

# Singleton export
pipeline_registry = type("PipelineRegistry", (), {
    "list": staticmethod(list_registered),
    "get": staticmethod(get),
    "get_module": staticmethod(get_module),
    "reload": staticmethod(reload),
})()
