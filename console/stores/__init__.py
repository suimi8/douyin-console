# -*- coding: utf-8 -*-
"""Domain-specific SQLite Store mixins composed by console.store.Store."""
from __future__ import annotations

from .schema import SchemaMigrationMixin
from .tenant import TenantMixin
from .live_ops import LiveOpsMixin
from .im_lead import ImLeadMixin
from .ai_interaction import AiInteractionMixin
from .content_library import ContentLibraryMixin
from .plugins_commerce import PluginsCommerceMixin
from .media_assets import MediaAssetsMixin
from .publishing import PublishingMixin
from .auto_edit import AutoEditMixin

__all__ = [
    "SchemaMigrationMixin",
    "TenantMixin",
    "LiveOpsMixin",
    "ImLeadMixin",
    "AiInteractionMixin",
    "ContentLibraryMixin",
    "PluginsCommerceMixin",
    "MediaAssetsMixin",
    "PublishingMixin",
    "AutoEditMixin",
]
