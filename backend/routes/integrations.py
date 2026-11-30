from fastapi import APIRouter, Depends, HTTPException
from typing import Literal

from models.auth import AuthUser
from schemas.integration import IntegrationUpdateRequest
from pydantic import BaseModel
from services.auth_service import require_developer
from services.integration_settings import (
    get_integration_settings,
    update_integration_settings,
)


integration_router = APIRouter()


@integration_router.get('/accounts/{store}')
def browser_account_status(store: str, _actor: AuthUser = Depends(require_developer)):
    from services.marketplace_session import browser_location,session_status
    from services.marketplace_intervention import enabled,pending
    try:return {**session_status(store),'enabled':enabled(store),'intervention':pending(store),'location':browser_location(store)}
    except ValueError as exc:raise HTTPException(400,str(exc))


class BrowserAccountUpdate(BaseModel):
    enabled:bool


class BrowserLocationUpdate(BaseModel):
    location: Literal['server', 'deusm2']


@integration_router.put('/accounts/{store}/location')
def configure_browser_location(store: str, payload: BrowserLocationUpdate, actor: AuthUser = Depends(require_developer)):
    from services.marketplace_intervention import enabled
    from services.marketplace_session import set_browser_location, start_validation
    try:
        changed = set_browser_location(store, payload.location)
        if changed and enabled(store):
            start_validation(store)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return browser_account_status(store, actor)


@integration_router.put('/accounts/{store}')
def configure_browser_account(store:str,payload:BrowserAccountUpdate,_actor:AuthUser=Depends(require_developer)):
    from services.marketplace_intervention import configure, enabled
    from services.marketplace_session import browser_location, start_validation
    try:
        was_enabled = enabled(store)
        configure(store,payload.enabled)
        if payload.enabled and not was_enabled and browser_location(store)=='deusm2':
            start_validation(store)
    except ValueError as exc:raise HTTPException(400,str(exc))
    return browser_account_status(store,_actor)


@integration_router.post('/accounts/{store}/connect')
def connect_browser_account(store: str, _actor: AuthUser = Depends(require_developer)):
    from services.marketplace_session import start_validation
    try:return start_validation(store)
    except ValueError as exc:raise HTTPException(409,str(exc))


@integration_router.post('/accounts/{store}/confirm')
def confirm_browser_account(store: str, _actor: AuthUser = Depends(require_developer)):
    from services.marketplace_session import finish_validation
    try:return finish_validation(store)
    except ValueError as exc:raise HTTPException(400,str(exc))


@integration_router.get('/mercado-livre/session')
def mercado_livre_session(_actor: AuthUser = Depends(require_developer)):
    from services.mercado_livre_session import session_status
    return session_status()


@integration_router.post('/mercado-livre/session')
def validate_mercado_livre_session(_actor: AuthUser = Depends(require_developer)):
    from services.mercado_livre_session import start_validation
    try:
        return start_validation()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@integration_router.get("")
def list_integrations(_actor: AuthUser = Depends(require_developer)):
    return get_integration_settings()


@integration_router.put("/{provider}")
def update_integration(
    provider: str,
    payload: IntegrationUpdateRequest,
    _actor: AuthUser = Depends(require_developer),
):
    try:
        result = update_integration_settings(provider, payload)
        if provider == "mercado_livre":
            from services.mercado_livre_api import search_mercado_livre

            search_mercado_livre.cache_clear()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
