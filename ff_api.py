import logging
import aiohttp
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional, Dict, Any

logger = logging.getLogger(__name__)

# =========================================================
# КОНФИГУРАЦИЯ API
# =========================================================

FF_API_BASE = "https://siambhau69.eu.cc"
DEFAULT_REGION = "bd"


@dataclass
class FFPlayerProfile:
    uid: str
    nickname: str = "Неизвестно"
    level: int = 0
    region: str = "BD"
    rank_br: int = 0
    rank_br_points: int = 0
    rank_cs: int = 0
    rank_cs_points: int = 0
    likes: int = 0
    exp: int = 0
    created_at: str = "Неизвестно"
    last_login: str = "Неизвестно"
    is_banned: bool = False
    ban_reason: str = ""
    guild_id: Optional[str] = None
    guild_name: Optional[str] = None
    guild_level: int = 0
    guild_members: int = 0
    guild_capacity: int = 0
    guild_owner: Optional[str] = None
    raw_data: dict = field(default_factory=dict)


class FreeFireAPI:
    def __init__(self, api_key: str, region: str = DEFAULT_REGION):
        self.api_key = api_key
        self.region = region.upper()
        self.base_url = FF_API_BASE
        self.cache = {}
        self.cache_ttl = timedelta(minutes=30)
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    async def get_player_profile(self, uid: str, region: Optional[str] = None) -> Optional[FFPlayerProfile]:
        uid = uid.strip()
        region = (region or self.region).upper()

        if not uid.isdigit():
            raise ValueError("UID должен состоять только из цифр.")
        if len(uid) < 8 or len(uid) > 12:
            raise ValueError("UID должен содержать от 8 до 12 цифр.")

        if not self.api_key:
            raise ValueError("API ключ не настроен. Добавь FF_API_KEY в .env")

        cache_key = f"{region}:{uid}"
        if cache_key in self.cache:
            timestamp, profile = self.cache[cache_key]
            if datetime.now() - timestamp < self.cache_ttl:
                return profile

        try:
            data = await self._fetch_player_info(uid, region)
            if not data:
                logger.warning(f"API не вернул данные для {uid}")
                return None

            profile = self._parse_player_data(data, uid, region)
            self.cache[cache_key] = (datetime.now(), profile)
            logger.info(f"✅ Профиль для {uid} получен из SiamBhau API")
            return profile

        except aiohttp.ClientError as e:
            logger.error(f"Ошибка сети: {e}")
            return None
        except Exception as e:
            logger.error(f"Ошибка получения профиля для {uid}: {e}")
            return None

    async def _fetch_player_info(self, uid: str, region: str) -> Optional[Dict]:
        url = f"{self.base_url}/freefireinfo/bhau"
        params = {
            "uid": uid,
            "region": region.lower(),
            "key": self.api_key
        }

        session = await self._get_session()
        try:
            async with session.get(url, params=params, timeout=15) as response:
                if response.status == 200:
                    return await response.json()
                elif response.status == 404:
                    logger.warning(f"Игрок {uid} не найден в регионе {region}")
                    return None
                else:
                    logger.warning(f"API вернул статус {response.status} для {uid}")
                    return None
        except aiohttp.ClientTimeout:
            logger.error(f"Таймаут при запросе к API для {uid}")
            return None

    def _parse_player_data(self, data: Dict, uid: str, region: str) -> FFPlayerProfile:
        """Парсит структуру из твоего JSON"""
        
        basic_info = data.get("basicInfo", {})
        clan_info = data.get("clanBasicInfo", {})
        social_info = data.get("socialInfo", {})

        # Преобразуем timestamp в дату
        def format_timestamp(ts):
            if not ts:
                return "Неизвестно"
            try:
                from datetime import datetime
                dt = datetime.fromtimestamp(int(ts))
                return dt.strftime("%d.%m.%Y %H:%M")
            except:
                return str(ts)

        return FFPlayerProfile(
            uid=uid,
            nickname=basic_info.get("nickname", "Неизвестно"),
            level=basic_info.get("level", 0),
            region=region,
            rank_br=basic_info.get("rank", 0),
            rank_br_points=basic_info.get("rankingPoints", 0),
            rank_cs=basic_info.get("csRank", 0),
            rank_cs_points=basic_info.get("csRankingPoints", 0),
            likes=basic_info.get("liked", 0),
            exp=basic_info.get("exp", 0),
            created_at=format_timestamp(basic_info.get("createAt")),
            last_login=format_timestamp(basic_info.get("lastLoginAt")),
            is_banned=False,
            ban_reason="",
            guild_id=str(clan_info.get("clanId")) if clan_info.get("clanId") else None,
            guild_name=clan_info.get("clanName"),
            guild_level=clan_info.get("clanLevel", 0),
            guild_members=clan_info.get("memberNum", 0),
            guild_capacity=clan_info.get("capacity", 0),
            guild_owner=str(clan_info.get("captainId")) if clan_info.get("captainId") else None,
            raw_data=data
        )