# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import pytest


def test_database_crud_action_unknown_provider_raises(system_executor, base_context, run_queue):
    executor, _, _ = system_executor
    action = {
        "actionName": "databaseCRUD",
        "actionData": {"targetSystem": "none", "databaseType": "unsupported"},
    }
    with pytest.raises(Exception, match="DB provider unimplemented"):
        executor.handle_action(action, {}, base_context, run_queue)


def test_database_crud_reads_its_mongodb_host_from_configuration(system_executor, base_context, run_queue,
                                                                 monkeypatch, tmp_path):
    """No cluster host in the code (A9): it is the credentials file's "host",
    else SCREENPLAN_MONGODB_HOST, else the action says what to set."""
    import json
    import sys
    import types
    import ScriptEngine.system_script_action_executor as ssae_mod

    connections = []

    class FakeCollection:
        def insert_one(self, item):
            return 'inserted'

    class FakeClient:
        def __init__(self, connection_string):
            connections.append(connection_string)

        def __getattr__(self, name):
            return FakeCollection()

    monkeypatch.setitem(sys.modules, 'pymongo', types.SimpleNamespace(MongoClient=FakeClient))
    credentials = tmp_path / 'service_credentials.json'
    monkeypatch.setattr(ssae_mod, 'SERVICE_CREDENTIALS_FILE_PATH', str(credentials))
    monkeypatch.delenv('SCREENPLAN_MONGODB_HOST', raising=False)
    executor, _, _ = system_executor
    action = {"actionName": "databaseCRUD", "actionData": {
        "targetSystem": "none", "databaseType": "mongoDB", "collectionName": "c", "actionType": "insert",
        "key": "k", "value": "1"}}

    credentials.write_text(json.dumps({"mongoDB": {"username": "u", "password": "p"}}))
    with pytest.raises(ValueError, match="SCREENPLAN_MONGODB_HOST"):
        executor.handle_action(action, {}, base_context, run_queue)
    monkeypatch.setenv('SCREENPLAN_MONGODB_HOST', 'cluster.from-env.example')
    executor.handle_action(action, {}, base_context, run_queue)
    credentials.write_text(json.dumps({"mongoDB": {"username": "u", "password": "p", "host": "cluster.example"}}))
    executor.handle_action(action, {}, base_context, run_queue)
    assert connections == ["mongodb+srv://u:p@cluster.from-env.example/?retryWrites=true&w=majority",
                           "mongodb+srv://u:p@cluster.example/?retryWrites=true&w=majority"]
