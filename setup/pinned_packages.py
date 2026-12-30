# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Whether the venv holds a package from the URL setup/venv_requirements.txt pins
it to.

A release build bundles whatever the build venv holds, and nothing reinstalls
the venv when a pin moves. So a build could ship an older pikvm_lib than the pin:
one without the timeouts the engine passes it, which fails every PiKVM run with
a TypeError. pip records where it installed a package from (direct_url.json,
PEP 610), which script_engine.spec compares with the pin before it builds.
"""
import json
import re
from importlib.metadata import PackageNotFoundError, distribution


def pinned_url(requirements_path, package):
    """The URL `package @ <url>` pins it to, or None when it is not pinned so."""
    pattern = re.compile(r'\s*' + re.escape(package) + r'\s*@\s*(\S+)', re.IGNORECASE)
    with open(requirements_path, encoding='utf-8') as requirements:
        for line in requirements:
            match = pattern.match(line)
            if match:
                return match.group(1)
    return None


def installed_from(package):
    """(url, editable) pip installed `package` from, or None when it is not
    installed or came from an index (no direct_url.json)."""
    try:
        dist = distribution(package)
    except PackageNotFoundError:
        return None
    text = dist.read_text('direct_url.json')
    if not text:
        return None
    info = json.loads(text)
    return info.get('url'), bool((info.get('dir_info') or {}).get('editable'))


def pin_problem(requirements_path, package):
    """Why the venv's `package` is not the pinned one, or None when it is (or
    the requirements pin no URL for it)."""
    pinned = pinned_url(requirements_path, package)
    if pinned is None:
        return None
    installed = installed_from(package)
    if installed is None:
        found = 'is not installed, or was installed from an index'
    else:
        url, editable = installed
        if url == pinned and not editable:
            return None
        found = ('is an editable install of {}' if editable else 'was installed from {}').format(url)
    return ('{package} in the build venv {found}, not the pinned {pinned}. '
            'Install the pin first: venv/bin/python -m pip install -r setup/venv_requirements.txt '
            '(venv\\Scripts\\python on Windows).').format(package=package, found=found, pinned=pinned)
