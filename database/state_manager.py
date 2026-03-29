from __future__ import annotations

"""
database/state_manager.py

Bot durum bilgisinin state.json dosyasına kaydedilmesi ve geri yüklenmesi.
Bot çökerse, yeniden başladığında mevcut pozisyonlara tekrar bağlanır.
"""

import json
import os
from dataclasses import asdict
from typing import Any, Optional

from loguru import logger

DEFAULT_STATE_PATH = "state.json"


class StateManager:
    """JSON tabanlı durum yöneticisi.

    Aktif pozisyonları, günlük PnL verilerini ve bot durumunu
    state.json dosyasına kaydeder / geri okur.

    Attributes:
        path: state.json dosya yolu.
        _state: Bellekteki durum verisi.
    """

    def __init__(self, path: str = DEFAULT_STATE_PATH) -> None:
        self.path = path
        self._state: dict[str, Any] = {}

    def load(self) -> dict[str, Any]:
        """Disk üzerindeki state.json dosyasını okur.

        Dosya yoksa veya bozuksa boş dict döner.

        Returns:
            Yüklenen durum verisi.
        """
        if not os.path.exists(self.path):
            logger.info(f"State dosyası bulunamadı: {self.path} — boş başlatılıyor")
            self._state = {}
            return self._state

        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self._state = json.load(f)
            logger.info(
                f"State yüklendi: {self.path} "
                f"({len(self._state.get('positions', []))} pozisyon)"
            )
        except (json.JSONDecodeError, IOError) as e:
            logger.error(f"State dosyası okunamadı: {e} — boş başlatılıyor")
            self._state = {}

        return self._state

    def save(self, state: dict[str, Any]) -> None:
        """Durum verisini state.json dosyasına yazar.

        Atomik yazma: önce .tmp dosyaya yazar, sonra rename ile taşır.
        Bu sayede yazma sırasında çökme durumunda veri kaybı önlenir.

        Args:
            state: Kaydedilecek durum verisi.
        """
        self._state = state
        tmp_path = self.path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self.path)
            logger.debug(f"State kaydedildi: {self.path}")
        except IOError as e:
            logger.error(f"State yazma hatası: {e}")
            # tmp dosya kaldıysa temizle
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def get(self, key: str, default: Any = None) -> Any:
        """Durum verisinden belirli bir anahtarı okur.

        Args:
            key: Okunacak anahtar.
            default: Anahtar bulunamazsa dönecek değer.

        Returns:
            Anahtara karşılık gelen değer veya default.
        """
        return self._state.get(key, default)

    def update(self, key: str, value: Any) -> None:
        """Tek bir anahtarı günceller ve diske yazar.

        Args:
            key: Güncellenecek anahtar.
            value: Yeni değer.
        """
        self._state[key] = value
        self.save(self._state)

    def clear(self) -> None:
        """Tüm durum verisini sıfırlar ve diske yazar."""
        self._state = {}
        self.save(self._state)
