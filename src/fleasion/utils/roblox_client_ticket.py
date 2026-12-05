"""Obtain Roblox Player authentication tickets from a selected web session."""

from __future__ import annotations

import time

import requests

_TICKET_ENDPOINT = 'https://auth.roblox.com/v1/authentication-ticket'


def get_auth_ticket(cookie: str) -> str | None:
    """Request a one-use Player ticket using an authorized Roblox web cookie."""
    if not cookie:
        return None
    headers = {
        'Cookie': f'.ROBLOSECURITY={cookie}',
        'Referer': 'https://www.roblox.com',
        'Content-Type': 'application/json',
    }
    try:
        response = requests.post(_TICKET_ENDPOINT, headers=headers, json={}, timeout=10)
        if response.status_code == 403 and 'x-csrf-token' in response.headers:
            headers['X-CSRF-TOKEN'] = response.headers['x-csrf-token']
            response = requests.post(_TICKET_ENDPOINT, headers=headers, json={}, timeout=10)
        if response.status_code == 200:
            return response.headers.get('rbx-authentication-ticket')
    except requests.RequestException:
        pass
    return None


def build_auth_ticket_app_uri(ticket: str, *, launch_time_ms: int | None = None) -> str:
    """Build the Player's standard authenticated app launch protocol URI."""
    if not ticket or any(c in ticket for c in ('+', '\r', '\n', '\x00')):
        msg = 'Invalid Roblox Player authentication ticket'
        raise ValueError(msg)
    timestamp = launch_time_ms if launch_time_ms is not None else int(time.time() * 1000)
    return (
        'roblox-player:1+launchmode:app+'
        f'gameinfo:{ticket}+launchtime:{timestamp}+'
        'robloxLocale:en_us+gameLocale:en_us+channel:+LaunchExp:InApp'
    )
