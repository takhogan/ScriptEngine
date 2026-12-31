# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
from ScriptEngine.common.logging.script_logger import ScriptLogger
# Light: screenplan-client-local-interface is imported only when a ScreenPlanAPI is built.
from ScriptEngine.clients.screenplan_api import ScreenPlanAPI
from ScriptEngine.common.enums import ScriptExecutionState
from ScriptEngine.common.script_engine_utils import state_eval
from ScriptEngine.common import secret_gate
script_logger = ScriptLogger()

class SecureSecret:
    def __init__(self, value):
        self._value = value
    
    def __str__(self):
        return "***** REDACTED SECRET *****"
    
    def __repr__(self):
        return "***** REDACTED SECRET *****"
    
    def get_value(self):
        return self._value

class UserSecretsHelper:
    """Runs a userSecretManagementAction against a secrets provider
    (ScriptEngine/providers.py): the controller's when the run is attached to
    one, else the keychain and SCREENPLAN_SECRET_<NAME>."""

    def __init__(self, provider=None):
        if provider is None:
            from ScriptEngine.providers import ControllerSecretsProvider
            provider = ControllerSecretsProvider(api_client=ScreenPlanAPI())
        self.provider = provider

    @property
    def api_client(self):
        """The controller client, for a helper on the controller's provider."""
        return getattr(self.provider, 'api_client', None)

    def handle_action(self, action, state):
        if action["actionData"]["userSecretActionType"] == "getSecret":
            # Before anything is sent: an unapproved secret stops the run here.
            try:
                secret_gate.check_get_secret(action)
            except secret_gate.SecretApprovalRequired:
                script_logger.log(
                    'getSecret: secret {} is not approved for this run; stopping the run for approval'.format(
                        action["actionData"]["secretName"]),
                    level='error'
                )
                script_logger.get_action_log().set_summary(
                    'needs approval: secret {}'.format(action["actionData"]["secretName"]))
                script_logger.get_action_log().set_status(secret_gate.NEEDS_APPROVAL)
                raise
            from ScriptEngine.providers import SecretUnavailable
            try:
                secret_value = self.provider.get_secret(action["actionData"]["secretName"])
            except SecretUnavailable as e:
                script_logger.log('getSecret: {}'.format(e), level='error')
                # Why, for the run's result (common/secret_errors.py); the executor names the script.
                if getattr(e, 'reason', None):
                    from ScriptEngine.common import secret_errors
                    secret_errors.note(
                        action["actionData"]["secretName"],
                        '{}-{}'.format(action.get('actionName'), action.get('actionGroup')),
                        e.reason)
                secret_value = None
                found = False
            else:
                found = True

            if found:
                state[action["actionData"]["outputVarName"]] = SecureSecret(secret_value)
                # The side it came from (this host's keychain, the account...), never the value.
                source = getattr(self.provider, 'last_source', None)
                script_logger.get_action_log().add_post_file(
                    'text',
                    'getUserSecret-log.txt',
                    f'Successfully retrieved secret {action["actionData"]["secretName"]}'
                    + (f' (from {source})' if isinstance(source, str) else '')
                )
                status = ScriptExecutionState.SUCCESS
            else:
                script_logger.get_action_log().add_post_file(
                    'text', 
                    'getUserSecret-error.txt',
                    f'Failed to retrieve secret {action["actionData"]["secretName"]}'
                )
                status = ScriptExecutionState.FAILURE

        elif action["actionData"]["userSecretActionType"] == "updateSecret":
            from ScriptEngine.providers import SecretUnavailable
            input_value = state_eval(action["actionData"]["inputExpression"], {}, state)
            try:
                self.provider.update_secret(
                    action["actionData"]["secretName"],
                    input_value.get_value() if isinstance(input_value, SecureSecret) else input_value
                )
                response = True
            except SecretUnavailable as e:
                script_logger.log('updateSecret: {}'.format(e), level='error')
                response = None

            if response is not None:
                script_logger.get_action_log().add_post_file(
                    'text',
                    'updateUserSecret-log.txt', 
                    f'Successfully updated secret {action["actionData"]["secretName"]}'
                )
                status = ScriptExecutionState.SUCCESS
            else:
                script_logger.get_action_log().add_post_file(
                    'text',
                    'updateUserSecret-error.txt',
                    f'Failed to update secret {action["actionData"]["secretName"]}'
                )
                status = ScriptExecutionState.FAILURE
        return status, state

