# ScriptEngine - Backend engine for ScreenPlan Scripts
# Copyright (C) 2024  ScriptEngine Contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, write to the Free Software Foundation, Inc.,
# 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA.

from abc import ABC, abstractmethod
from typing import List


class DeviceManager(ABC):
    # Whether the device's screen sends video. A device that can lose its video
    # (a PC behind a KVM with no signal: asleep, off, or in firmware that drives
    # no display) sets it False and has screenshot() return its own "no video"
    # frame at once, rather than raise after a long wait: that frame is a screen
    # like any other, which a script detects with a template and branches on.
    # It sets it True on a live frame. None: the device cannot lose video, or has
    # not been looked at yet.
    video_online = None

    @abstractmethod
    def ensure_device_initialized(self):
        raise NotImplementedError(f"ensure_device_initialized not implemented for {self.__class__.__name__}")

    @abstractmethod
    def get_status(self):
        raise NotImplementedError(f"get_status not implemented for {self.__class__.__name__}")

    @abstractmethod
    def screenshot(self):
        raise NotImplementedError(f"screenshot not implemented for {self.__class__.__name__}")

    @abstractmethod
    def key_down(self):
        raise NotImplementedError(f"key_down not implemented for {self.__class__.__name__}")

    @abstractmethod
    def key_up(self):
        raise NotImplementedError(f"key_up not implemented for {self.__class__.__name__}")

    @abstractmethod
    def key_press(self):
        raise NotImplementedError(f"key press not implemented for {self.__class__.__name__}")

    @abstractmethod
    def hotkey(self):
        raise NotImplementedError(f"hotkey not implemented for {self.__class__.__name__}")

    @abstractmethod
    def mouse_down(self):
        raise NotImplementedError(f"mouse_down not implemented for {self.__class__.__name__}")

    @abstractmethod
    def mouse_up(self):
        raise NotImplementedError(f"mouse_up not implemented for {self.__class__.__name__}")

    @abstractmethod
    def smooth_move(self):
        raise NotImplementedError(f"mouse_move not implemented for {self.__class__.__name__}")

    @abstractmethod
    def click(self):
        raise NotImplementedError(f"click not implemented for {self.__class__.__name__}")
    
    @abstractmethod
    def click_and_drag(self):
        raise NotImplementedError(f"click_and_drag not implemented for {self.__class__.__name__}")

    def live_drag(self, source_x, source_y, target_x, target_y, duration_ms):
        """The editor's drag (helpers/live_input.py): a short path over about
        duration_ms instead of a humanized one. A device type without its own
        does a script drag."""
        return self.click_and_drag(source_x, source_y, target_x, target_y)

    @abstractmethod
    def scroll(self):
        raise NotImplementedError(f"scroll not implemented for {self.__class__.__name__}")
    
    @abstractmethod
    def start_device(self):
        raise NotImplementedError(f"start_device not implemented for {self.__class__.__name__}")

    @abstractmethod
    def stop_device(self):
        raise NotImplementedError(f"stop_device not implemented for {self.__class__.__name__}")
    
    @abstractmethod
    def list_applications(self) -> dict[str, str]:
        raise NotImplementedError(f"list_applications not implemented for {self.__class__.__name__}")
    
    @abstractmethod
    def start_application(self, application_path : str, args : List[str] | None):
        raise NotImplementedError(f"start_application not implemented for {self.__class__.__name__}")
    
    @abstractmethod
    def stop_application(self, application_name : str):
        raise NotImplementedError(f"stop_application not implemented for {self.__class__.__name__}")