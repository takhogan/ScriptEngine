# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
from typing import Dict, Optional, Literal, List, Tuple
from dataclasses import dataclass, field

from ScriptEngine.common.logging.script_logger import ScriptLogger
from ScriptEngine.common.constants.script_engine_constants import DATA_ROOT


script_logger = ScriptLogger()


@dataclass
class ScreenPlanAPIRequest:
    method: Literal['GET', 'POST']
    path: str
    payload: Dict
    files: Optional[List[Tuple[str, Tuple[str, bytes, str]]]] = field(default=None)

class ScreenPlanAPI:
    """The engine's requests to this machine's controller.

    screenplan-client-local-interface finds the controller (the token and
    config paths the controller passes in SCREENPLAN_AUTH_HASH_PATH and
    SCREENPLAN_SERVER_CONFIG_PATH, else the per-user app data folder), reads its
    token on every request, and waits out a token rotation on a 403.
    """

    def __init__(self):
        # Only a run attached to a controller (--screen-plan-server-attached)
        # gets here, so the package is an extra: screenplan[controller].
        try:
            from screenplan_client_local_interface import ClientLocalInterface
        except ImportError as e:
            raise ImportError(
                '--screen-plan-server-attached needs screenplan-client-local-interface: '
                "pip install 'screenplan[controller]'") from e
        self.local = ClientLocalInterface(data_root=DATA_ROOT, timeout=None)

    def send_request(self, request: ScreenPlanAPIRequest) -> Optional[Dict]:
        """Answers the controller's JSON ({'data': text} for a text answer), or
        None when the request failed. The local interface retries a 403 once
        itself, after a token rotation."""
        path = '/api/' + request.path.lstrip('/')
        script_logger.log(f'sending {request.method} request to {path}')
        if request.files:
            script_logger.log('sending files:', len(request.files), request.payload, level='debug')
        try:
            answer = self.local.request(
                request.method, path,
                body=request.payload if request.method == 'POST' else None,
                files=request.files or None,
            )
        except Exception as e:
            script_logger.log(f'Request failed: {e}', level='error')
            # The controller's error body, for a caller that reads a typed reason (providers.py get_secret).
            body = getattr(e, 'body', None)
            self.last_error_body = body if isinstance(body, dict) else None
            return None
        self.last_error_body = None
        return {'data': answer} if isinstance(answer, str) else answer
