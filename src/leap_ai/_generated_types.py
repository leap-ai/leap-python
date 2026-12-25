"""Generated from openapi/openapi.json by scripts/generate_types.py. Do not edit by hand."""

from __future__ import annotations

from typing import Any, Literal, TypedDict, Union

OPENAPI_VERSION: str = '1.0.0'
OPENAPI_OPERATION_COUNT: int = 35

OPENAPI_OPERATIONS: dict[str, dict[str, Any]] = {
    'cancelGeneration': {'method': 'POST', 'path': '/v1/generations/{id}/cancel', 'auth': True, 'content_types': [], 'query_params': []},
    'completeUpload': {'method': 'POST', 'path': '/v1/uploads/{id}/complete', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'createBatch': {'method': 'POST', 'path': '/v1/batches', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'createCharacter': {'method': 'POST', 'path': '/v1/characters', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'createGeneration': {'method': 'POST', 'path': '/v1/generations', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'createQuote': {'method': 'POST', 'path': '/v1/quotes', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'createUpload': {'method': 'POST', 'path': '/v1/uploads', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'createWebhookEndpoint': {'method': 'POST', 'path': '/v1/webhook_endpoints', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'deleteCharacter': {'method': 'DELETE', 'path': '/v1/characters/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'deleteFile': {'method': 'DELETE', 'path': '/v1/files/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'deleteWebhookEndpoint': {'method': 'DELETE', 'path': '/v1/webhook_endpoints/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'keepGenerationOutput': {'method': 'POST', 'path': '/v1/generations/{id}/outputs/{index}/file', 'auth': True, 'content_types': [], 'query_params': []},
    'listCharacters': {'method': 'GET', 'path': '/v1/characters', 'auth': True, 'content_types': [], 'query_params': ['cursor', 'limit']},
    'listEventDeliveries': {'method': 'GET', 'path': '/v1/events/{id}/deliveries', 'auth': True, 'content_types': [], 'query_params': ['cursor', 'limit']},
    'listEvents': {'method': 'GET', 'path': '/v1/events', 'auth': True, 'content_types': [], 'query_params': ['cursor', 'limit', 'type']},
    'listGenerations': {'method': 'GET', 'path': '/v1/generations', 'auth': True, 'content_types': [], 'query_params': ['cursor', 'limit', 'model', 'source', 'status']},
    'listModels': {'method': 'GET', 'path': '/v1/models', 'auth': True, 'content_types': [], 'query_params': []},
    'listPublicModels': {'method': 'GET', 'path': '/v1/public/models', 'auth': False, 'content_types': [], 'query_params': []},
    'listWebhookEndpoints': {'method': 'GET', 'path': '/v1/webhook_endpoints', 'auth': True, 'content_types': [], 'query_params': ['cursor', 'limit']},
    'redeliverEvent': {'method': 'POST', 'path': '/v1/events/{id}/redeliver', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'retrieveBatch': {'method': 'GET', 'path': '/v1/batches/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'retrieveCharacter': {'method': 'GET', 'path': '/v1/characters/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'retrieveCredits': {'method': 'GET', 'path': '/v1/credits', 'auth': True, 'content_types': [], 'query_params': []},
    'retrieveDefaultWebhookSecret': {'method': 'GET', 'path': '/v1/webhooks/default/secret', 'auth': True, 'content_types': [], 'query_params': []},
    'retrieveEvent': {'method': 'GET', 'path': '/v1/events/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'retrieveFile': {'method': 'GET', 'path': '/v1/files/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'retrieveGeneration': {'method': 'GET', 'path': '/v1/generations/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'retrieveModel': {'method': 'GET', 'path': '/v1/models/{creator}/{name}', 'auth': True, 'content_types': [], 'query_params': []},
    'retrievePublicModel': {'method': 'GET', 'path': '/v1/public/models/{creator}/{name}', 'auth': False, 'content_types': [], 'query_params': []},
    'retrieveWebhookEndpoint': {'method': 'GET', 'path': '/v1/webhook_endpoints/{id}', 'auth': True, 'content_types': [], 'query_params': []},
    'rotateWebhookSecret': {'method': 'POST', 'path': '/v1/webhook_endpoints/{id}/rotate_secret', 'auth': True, 'content_types': [], 'query_params': []},
    'testWebhookEndpoint': {'method': 'POST', 'path': '/v1/webhook_endpoints/{id}/test', 'auth': True, 'content_types': [], 'query_params': []},
    'updateCharacter': {'method': 'PATCH', 'path': '/v1/characters/{id}', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'updateWebhookEndpoint': {'method': 'PATCH', 'path': '/v1/webhook_endpoints/{id}', 'auth': True, 'content_types': ['application/json'], 'query_params': []},
    'uploadFile': {'method': 'POST', 'path': '/v1/files', 'auth': True, 'content_types': ['image/jpeg', 'image/png', 'image/webp'], 'query_params': ['filename']},
}

class Batch(TypedDict, total=False):
    id: str  # required
    object: Literal['batch']  # required
    data: list[Generation]  # required

class Character(TypedDict, total=False):
    id: str  # required
    object: Literal['character']  # required
    beta: Literal[True]  # required
    name: str  # required
    images: list[dict[str, Any]]  # required
    created_at: str  # required
    updated_at: str  # required

class CharacterList(TypedDict, total=False):
    object: Literal['list']  # required
    url: str  # required
    data: list[Character]  # required
    has_more: bool  # required
    next_cursor: Union[str, None]  # required

class CharacterRequest(TypedDict, total=False):
    name: str  # required
    images: list[str]  # required

class CharacterUpdate(TypedDict, total=False):
    name: str
    images: list[str]

class Credits(TypedDict, total=False):
    object: Literal['credits']  # required
    available_usd: str  # required
    held_usd: str  # required
    welcome: dict[str, Any]  # required
    auto_top_up: dict[str, Any]  # required
    membership: Union[dict[str, Any], None]  # required
    add_credits_url: str  # required

class DeletedCharacter(TypedDict, total=False):
    id: str  # required
    object: Literal['character']  # required
    beta: Literal[True]  # required
    deleted: Literal[True]  # required

class DeletedFile(TypedDict, total=False):
    id: str  # required
    object: Literal['file']  # required
    deleted: Literal[True]  # required

class DeletedWebhookEndpoint(TypedDict, total=False):
    id: str  # required
    object: Literal['webhook_endpoint']  # required
    deleted: Literal[True]  # required

class Error(TypedDict, total=False):
    error: dict[str, Any]  # required

class Event(TypedDict, total=False):
    id: str  # required
    object: Literal['event']  # required
    type: Literal['generation.succeeded', 'generation.failed', 'generation.canceled', 'batch.completed', 'webhook.test']  # required
    api_version: str  # required
    created_at: str  # required
    data: dict[str, Any]  # required

class EventList(TypedDict, total=False):
    object: Literal['list']  # required
    url: str  # required
    data: list[Event]  # required
    has_more: bool  # required
    next_cursor: Union[str, None]  # required

class File(TypedDict, total=False):
    id: str  # required
    object: Literal['file']  # required
    content_type: str  # required
    bytes: int  # required
    width: Union[int, None]  # required
    height: Union[int, None]  # required
    duration: Union[Union[int, float], None]  # required
    filename: Union[str, None]  # required
    url: str  # required
    created_at: str  # required

class Generation(TypedDict, total=False):
    id: str  # required
    object: Literal['generation']  # required
    model: str  # required
    modality: Literal['image', 'video', 'audio', '3d', 'text']  # required
    status: Literal['queued', 'running', 'succeeded', 'failed', 'canceled']  # required
    provider: Union[str, None]  # required
    revision: str  # required
    input: dict[str, Any]  # required
    output: list[dict[str, Any]]  # required
    preview: dict[str, Any]
    error: Union[dict[str, Any], None]  # required
    failure_cause: Union[Literal['provider_error', 'provider_refused', 'photo_blocked', 'timeout', 'outage', 'input_removed', 'input_rejected'], None]  # required
    usage: dict[str, Any]  # required
    source: Union[Literal['studio', 'api', 'mcp'], None]  # required
    batch_id: Union[str, None]  # required
    created_at: str  # required
    started_at: Union[str, None]  # required
    completed_at: Union[str, None]  # required
    deleted_at: Union[str, None]  # required
    slow_at: Union[str, None]  # required
    deadline_at: Union[str, None]  # required
    suggested_recipe: Union[dict[str, Any], None]  # required

class GenerationList(TypedDict, total=False):
    object: Literal['list']  # required
    url: str  # required
    data: list[Generation]  # required
    has_more: bool  # required
    next_cursor: Union[str, None]  # required

class GenerationRequest(TypedDict, total=False):
    model: str  # required
    input: dict[str, Any]
    webhook: str

class Model(TypedDict, total=False):
    id: str  # required
    object: Literal['model']  # required
    type: Literal['model', 'preset']  # required
    name: str  # required
    creator: str  # required
    modality: Literal['image', 'video', 'audio', '3d', 'text']  # required
    tasks: list[Literal['text-to-image', 'image-edit', 'outpaint', 'upscale-image', 'remove-background', 'try-on', 'text-to-video', 'image-to-video', 'video-to-video', 'upscale-video', 'lip-sync', 'talking-avatar', 'text-to-speech', 'voice-clone', 'text-to-music', 'sound-effects', 'image-to-3d', 'text-to-3d', 'video-to-audio', 'speech-to-speech', 'motion-transfer', 'speech-to-text', 'captions', 'video-to-image', 'animate-3d']]  # required
    description: str  # required
    revision: str  # required
    version: Union[int, None]  # required
    latest: bool  # required
    status: Literal['preview', 'stable', 'deprecated', 'retired']  # required
    deprecation: Union[dict[str, Any], None]  # required
    added: str
    pricing: dict[str, Any]  # required
    guide: dict[str, Any]
    outcome: dict[str, Any]
    cover: dict[str, Any]
    gallery: list[dict[str, Any]]
    photo: dict[str, Any]
    still: dict[str, Any]
    expected_seconds: int
    first_image_free: Literal[True]

class ModelList(TypedDict, total=False):
    object: Literal['list']  # required
    data: list[Model]  # required

class ModelWithSchema(TypedDict, total=False):
    id: str  # required
    object: Literal['model']  # required
    type: Literal['model', 'preset']  # required
    name: str  # required
    creator: str  # required
    modality: Literal['image', 'video', 'audio', '3d', 'text']  # required
    tasks: list[Literal['text-to-image', 'image-edit', 'outpaint', 'upscale-image', 'remove-background', 'try-on', 'text-to-video', 'image-to-video', 'video-to-video', 'upscale-video', 'lip-sync', 'talking-avatar', 'text-to-speech', 'voice-clone', 'text-to-music', 'sound-effects', 'image-to-3d', 'text-to-3d', 'video-to-audio', 'speech-to-speech', 'motion-transfer', 'speech-to-text', 'captions', 'video-to-image', 'animate-3d']]  # required
    description: str  # required
    revision: str  # required
    version: Union[int, None]  # required
    latest: bool  # required
    status: Literal['preview', 'stable', 'deprecated', 'retired']  # required
    deprecation: Union[dict[str, Any], None]  # required
    added: str
    pricing: dict[str, Any]  # required
    guide: dict[str, Any]
    outcome: dict[str, Any]
    cover: dict[str, Any]
    gallery: list[dict[str, Any]]
    photo: dict[str, Any]
    still: dict[str, Any]
    expected_seconds: int
    first_image_free: Literal[True]
    unavailable: dict[str, Any]
    input_schema: dict[str, Any]  # required

class Quote(TypedDict, total=False):
    object: Literal['quote']  # required
    model: str  # required
    revision: str  # required
    input: dict[str, Any]  # required
    cost_usd: str  # required
    hold_usd: str  # required
    note: str
    clip: dict[str, Any]

class Upload(TypedDict, total=False):
    id: str  # required
    object: Literal['upload']  # required
    content_type: str  # required
    bytes: int  # required
    filename: Union[str, None]  # required
    upload_url: str  # required
    upload_method: Literal['PUT']  # required
    upload_headers: dict[str, Any]  # required
    expires_at: str  # required

class UploadRequest(TypedDict, total=False):
    content_type: Literal['video/mp4', 'video/quicktime', 'video/webm', 'audio/mpeg', 'audio/mp3', 'audio/wav', 'audio/x-wav', 'audio/wave', 'audio/mp4', 'audio/x-m4a']  # required
    bytes: int  # required
    filename: str

class WebhookDelivery(TypedDict, total=False):
    id: str  # required
    object: Literal['webhook_delivery']  # required
    event: str  # required
    endpoint: Union[str, None]  # required
    url: str  # required
    status: Literal['pending', 'succeeded', 'failed']  # required
    attempts: list[dict[str, Any]]  # required
    next_attempt_at: Union[str, None]  # required
    created_at: str  # required
    completed_at: Union[str, None]  # required

class WebhookDeliveryList(TypedDict, total=False):
    object: Literal['list']  # required
    url: str  # required
    data: list[WebhookDelivery]  # required
    has_more: bool  # required
    next_cursor: Union[str, None]  # required

class WebhookEndpoint(TypedDict, total=False):
    id: str  # required
    object: Literal['webhook_endpoint']  # required
    url: str  # required
    description: Union[str, None]  # required
    events: list[str]  # required
    disabled: bool  # required
    disabled_reason: Union[str, None]  # required
    created_at: str  # required
    updated_at: str  # required

class WebhookEndpointList(TypedDict, total=False):
    object: Literal['list']  # required
    url: str  # required
    data: list[WebhookEndpoint]  # required
    has_more: bool  # required
    next_cursor: Union[str, None]  # required

class WebhookEndpointRequest(TypedDict, total=False):
    url: str  # required
    events: list[Literal['*', 'generation.succeeded', 'generation.failed', 'generation.canceled', 'batch.completed']]
    description: Union[str, None]

class WebhookEndpointUpdate(TypedDict, total=False):
    url: str
    events: list[Literal['*', 'generation.succeeded', 'generation.failed', 'generation.canceled', 'batch.completed']]
    description: Union[str, None]
    disabled: bool

class WebhookEndpointWithSecret(TypedDict, total=False):
    id: str  # required
    object: Literal['webhook_endpoint']  # required
    url: str  # required
    description: Union[str, None]  # required
    events: list[str]  # required
    disabled: bool  # required
    disabled_reason: Union[str, None]  # required
    created_at: str  # required
    updated_at: str  # required
    secret: str  # required

class WebhookSecret(TypedDict, total=False):
    object: Literal['webhook_secret']  # required
    secret: str  # required
