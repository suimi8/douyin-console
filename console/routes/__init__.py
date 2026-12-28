"""Domain route composition. Importing an individual router must not bootstrap the app."""
from __future__ import annotations

from importlib import import_module
from typing import Any

from fastapi import FastAPI


def register_routes(app: FastAPI) -> dict[str, Any]:
    """Attach domain routes ahead of the SPA fallback and expose legacy API names."""
    from ..platforms import get_platform_registry
    from . import (accounts_hub, ai_analyze_routes, ai_proxies, alerts_ext, analysis_history,
                   analytics_alerts, attribution_graph, audit_export, auth, auto_edit,
                   collector_schedule, comment_ai_routes, commerce, creator_ai, creator_insights,
                   discover_me, douyin_publish, ecommerce_suite, im, image_toolkit, live,
                   live_engine, llm_hub, manifest_compiler, media_assets, media_parse,
                   motion_studio, notify_overnight, outbound, overview, platform_ops, platforms,
                   plugins_hub, publish_flow, publish_insights, publish_jobs, runtime_ops,
                   self_test_routes, user_batch, verify_official_routes, xhs_studio)

    get_platform_registry()
    legacy = [
        auth, im, live, audit_export, commerce, verify_official_routes,
        analytics_alerts, runtime_ops, collector_schedule, discover_me, user_batch,
        media_parse, comment_ai_routes, llm_hub, ai_analyze_routes, live_engine,
        accounts_hub, plugins_hub,
    ]
    try:
        legacy.append(import_module('.lead', __name__))
    except ModuleNotFoundError as exc:
        if exc.name != f"{__name__}.lead":
            raise
    legacy.append(outbound)
    domains = [*legacy, ai_proxies, alerts_ext, attribution_graph, auto_edit, motion_studio, platforms,
               xhs_studio, platform_ops, media_assets, douyin_publish, manifest_compiler,
               publish_flow, publish_insights, publish_jobs, creator_insights, creator_ai,
               analysis_history, overview, image_toolkit, ecommerce_suite, notify_overnight,
               self_test_routes]

    # Keep the flat route table (including on FastAPI versions with nested routers).
    # Starlette matches in declaration order; the SPA must never shadow GET endpoints.
    routes = app.router.routes
    fallbacks = [r for r in routes if getattr(r, 'path', '') == '/{spa_path:path}']
    routes[:] = [r for r in routes if r not in fallbacks]
    for module in domains:
        routes.extend(module.router.routes)
    routes.extend(fallbacks)

    exports: dict[str, Any] = {}
    for module in legacy:
        for name in getattr(module, '__all__', ()):
            exports.setdefault(name, getattr(module, name))
    return exports
