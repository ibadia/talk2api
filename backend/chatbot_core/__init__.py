"""Framework-free core logic for OpenAPI importing and workflow execution.

This package intentionally has zero Django imports so its contracts and golden
fixtures remain portable.
"""

from chatbot_core.importer.types import DESCRIPTOR_FORMAT_VERSION
from chatbot_core.workflow.types import WORKFLOW_FORMAT_VERSION

__all__ = [
    "DESCRIPTOR_FORMAT_VERSION",
    "WORKFLOW_FORMAT_VERSION",
]
