import os
import json
import queue
import time
import threading
import traceback
from pathlib import Path
import requests

from endstone.inventory import ItemStack
from endstone.nbt import (
    CompoundTag, ListTag, ByteTag, ShortTag, IntTag, LongTag,
    FloatTag, DoubleTag, ByteArrayTag, IntArrayTag, StringTag
)

# นำเข้าคลาสที่เกี่ยวกับเอฟเฟกต์ตามเวอร์ชันของ Endstone (ถ้ามี)
try:
    from endstone.potion import EffectType, Effect
    HAS_EFFECTS_API = True
except ImportError:
    HAS_EFFECTS_API = False

# ----------------------------------------------------------------
# 1. ฟังก์ชันจัดการ NBT Serialization (แปลงข้อมูล NBT ไป-กลับ JSON)
# ----------------------------------------------------------------

def serialize_nbt(tag) -> dict:
    """แปลง NBT Tag เป็นโครงสร้าง Dict ที่สามารถเขียนเป็น JSON ได้และเก็บชนิดตัวแปรไว้ครบถ้วน"""
    if tag is None:
        return None
    cls_name = type(tag).__name__
    
    if cls_name == 'CompoundTag':
        return {
            "type": "Compound",
            "value": {k: serialize_nbt(v) for k, v in tag.items()}
        }
    elif cls_name == 'ListTag':
        return {
            "type": "List",
            "value": [serialize_nbt(v) for v in tag]
        }
    elif cls_name in ['ByteTag', 'ShortTag', 'IntTag', 'LongTag', 'FloatTag', 'DoubleTag', 'StringTag']:
        return {
            "type": cls_name.replace('Tag', ''),
            "value": tag.value
        }
    elif cls_name in ['ByteArrayTag', 'IntArrayTag']:
        return {
            "type": cls_name.replace('Tag', ''),
            "value": list(tag.value)
        }
    return None

def deserialize_nbt(data: dict):
    """แปลงข้อมูล Dict จาก JSON กลับมาเป็น NBT Tag Object ของ Endstone"""
    if data is None:
        return None
    t = data.get("type")
    val = data.get("value")
    
    if t == "Compound":
        compound = CompoundTag()
        for k, v in val.items():
            child = deserialize_nbt(v)
            if child is not None:
                compound[k] = child
        return compound
    elif t == "List":
        lst = ListTag()
        for v in val:
            child = deserialize_nbt(v)
            if child is not None:
                lst.append(child)
        return lst
    elif t == "Byte":
        return ByteTag(int(val))
    elif t == "Short":
        return ShortTag(int(val))
    elif t == "Int":
        return IntTag(int(val))
    elif t == "Long":
        return LongTag(int(val))
    elif t == "Float":
        return FloatTag(float(val))
    elif t == "Double":
        return DoubleTag(float(val))
    elif t == "String":
        return StringTag(str(val))
    elif t == "ByteArray":
        return ByteArrayTag(bytes(val))
    elif t == "IntArray":
        return IntArrayTag(list(val))
    return None

# ----------------------------------------------------------------
# 2. ฟังก์ชันแปลงข้อมูลผู้เล่น (Serialize / Deserialize Player Data)
# ----------------------------------------------------------------

def serialize_item(item: ItemStack) -> dict:
    """แปลง ItemStack เป็นโครงสร้างข้อมูล Dict เพื่อส่งขึ้น API"""
    # ช่องว่างใน Endstone อาจคืนเป็น None หรือไอเท็ม air ที่ amount = 0
    # ถือว่าเป็นช่องว่างทั้งคู่ (ไม่เก็บลง DB เพื่อกัน ItemStack amount 0 ตอน deserialize)
    if item is None or int(item.amount) <= 0:
        return None

    # ดึงค่า Type ของไอเท็ม (รองรับกรณีไอเท็มส่งกลับมาเป็น String หรือ Object)
    item_type = item.type
    if not isinstance(item_type, str) and hasattr(item_type, 'id'):
        item_type = item_type.id
        
    return {
        "type": str(item_type),
        "amount": int(item.amount),
        "data": int(item.data),
        "nbt": serialize_nbt(item.nbt) if item.nbt else None
    }

def deserialize_item(data: dict) -> ItemStack:
    """สร้าง ItemStack ขึ้นมาใหม่จากข้อมูล Dict ที่ดึงมาจาก API"""
    # None หรือ amount <= 0 (air/ช่องว่าง หรือข้อมูลเก่าที่เคยเก็บ amount 0) ให้คืน None
    # เพื่อให้ set_item(i, None) เคลียร์ช่อง แทนที่จะสร้าง ItemStack amount 0 (ผิดกฎ 1-255)
    if data is None or int(data.get("amount", 0)) <= 0:
        return None
    # โครงสร้างตัวสร้าง ItemStack: (type: str, amount: int, data: int)
    item = ItemStack(data["type"], data.get("amount", 1), data.get("data", 0))
    if data.get("nbt"):
        item.nbt = deserialize_nbt(data["nbt"])
    return item

def serialize_inventory(player) -> dict:
    """ดึงข้อมูลสิ่งของของผู้เล่นทุกคนรวมถึงเกราะและ Offhand"""
    inv = player.inventory
    
    # 1. Main Inventory (ช่องเก็บของหลัก 36 ช่อง)
    main_slots = []
    for i in range(inv.size):
        main_slots.append(serialize_item(inv.get_item(i)))
        
    # 2. Armor slots (ชุดเกราะ 4 ชิ้น)
    armor_slots = {
        "helmet": serialize_item(inv.helmet),
        "chestplate": serialize_item(inv.chestplate),
        "leggings": serialize_item(inv.leggings),
        "boots": serialize_item(inv.boots)
    }
    
    # 3. Offhand slot (มือสำรอง)
    offhand = serialize_item(inv.item_in_off_hand)
    
    return {
        "main": main_slots,
        "armor": armor_slots,
        "offhand": offhand
    }

def deserialize_inventory(player, inv_data: dict):
    """ฟื้นฟูข้อมูลสิ่งของ เกราะ และ Offhand กลับเข้าตัวผู้เล่น"""
    if not inv_data:
        return
    
    inv = player.inventory
    
    # 1. คืนค่า Main Inventory
    main_slots = inv_data.get("main", [])
    for i in range(min(inv.size, len(main_slots))):
        item = deserialize_item(main_slots[i])
        inv.set_item(i, item)
        
    # 2. คืนค่า Armor
    armor = inv_data.get("armor", {})
    if armor:
        inv.helmet = deserialize_item(armor.get("helmet"))
        inv.chestplate = deserialize_item(armor.get("chestplate"))
        inv.leggings = deserialize_item(armor.get("leggings"))
        inv.boots = deserialize_item(armor.get("boots"))
        
    # 3. คืนค่า Offhand
    if "offhand" in inv_data:
        inv.item_in_off_hand = deserialize_item(inv_data["offhand"])

def serialize_effects(player) -> list:
    """แปลง Potion Effects ที่มีอยู่บนตัวผู้เล่น"""
    if not HAS_EFFECTS_API or not hasattr(player, 'active_effects'):
        return []
    
    effects = []
    try:
        for eff in player.active_effects:
            eff_type = eff.type
            type_name = eff_type.name if hasattr(eff_type, 'name') else str(eff_type)
            effects.append({
                "type": type_name,
                "amplifier": int(getattr(eff, 'amplifier', 0)),
                "duration": int(getattr(eff, 'duration', 0)),
                "ambient": bool(getattr(eff, 'ambient', False)),
                "particles": bool(getattr(eff, 'particles', True)),
                "icon": bool(getattr(eff, 'icon', True))
            })
    except Exception:
        pass
    return effects

def deserialize_effects(player, effects_data: list):
    """ฟื้นฟู Potion Effects กลับเข้าตัวผู้เล่น"""
    if not HAS_EFFECTS_API or not hasattr(player, 'add_effect') or not effects_data:
        return
    
    try:
        # ล้าง Potion Effects เดิมทั้งหมดออกก่อน
        if hasattr(player, 'active_effects') and hasattr(player, 'remove_effect'):
            for eff in list(player.active_effects):
                player.remove_effect(eff.type)
                
        # ใส่เอฟเฟกต์ใหม่เข้าไป
        for data in effects_data:
            type_str = data.get("type")
            eff_type = getattr(EffectType, type_str.upper(), None)
            if eff_type is None:
                cleaned_name = type_str.split('.')[-1].upper()
                eff_type = getattr(EffectType, cleaned_name, None)
                
            if eff_type:
                # สร้างเอฟเฟกต์ (Type, duration, amplifier)
                eff = Effect(
                    eff_type, 
                    int(data.get("duration", 200)), 
                    int(data.get("amplifier", 0))
                )
                # กำหนดค่าสถานะการแสดงผล
                for flag in ['ambient', 'particles', 'icon']:
                    if hasattr(eff, flag) and flag in data:
                        setattr(eff, flag, data[flag])
                player.add_effect(eff)
    except Exception:
        pass

# ----------------------------------------------------------------
# 3. คลาสประมวลผลคิว HTTP เบื้องหลัง (Background Async Processor)
# ----------------------------------------------------------------

class SyncQueueProcessor:
    """ประมวลผลคิว HTTP Request แบบ Asynchronous แยกทำงานบน Background Thread"""
    def __init__(self, api_url: str, api_key: str, fallback_dir: Path, logger):
        self.api_url = api_url
        self.api_key = api_key
        self.fallback_dir = fallback_dir
        self.logger = logger
        
        self.queue = queue.Queue()
        self.running = True
        self.worker_thread = threading.Thread(target=self._worker, name="DataSync-Worker", daemon=True)
        self.worker_thread.start()

    def enqueue(self, task_type: str, uuid: str, payload: dict = None, callback = None):
        """ส่งงานเข้าคิวเบื้องหลัง"""
        self.queue.put({
            "type": task_type, # 'save', 'unlock'
            "uuid": uuid,
            "payload": payload,
            "callback": callback,
            "retry_count": 0
        })

    def _worker(self):
        """ฟังก์ชันวนลูปดึงงานจากคิวมาทำบน Background Thread"""
        while self.running or not self.queue.empty():
            try:
                try:
                    task = self.queue.get(timeout=1.0)
                except queue.Empty:
                    continue
                
                task_type = task["type"]
                uuid = task["uuid"]
                payload = task["payload"]
                retry_count = task["retry_count"]
                callback = task["callback"]
                
                success = False
                if task_type == 'save':
                    success = self._send_save_request(uuid, payload)
                    if not success:
                        # หากยิงเซฟล้มเหลว (เช่น API ล่ม)
                        if retry_count < 3:
                            task["retry_count"] += 1
                            self.logger.warning(f"Failed to save player {uuid} via API. Retrying {task['retry_count']}/3 in 3s...")
                            time.sleep(3)
                            self.queue.put(task)
                        else:
                            # ครบ 3 ครั้ง ย้ายไปบันทึก Local Fallback
                            self.logger.error(f"All API save retries failed for {uuid}. Writing to local fallback!")
                            self._write_local_fallback(uuid, payload)
                            # ส่งต่อการทำงาน callback (ถึงแม้ล้มเหลวก็ต้องคืนค่าว่าทำ Local Fallback แล้ว)
                            if callback:
                                callback(False, payload)
                    else:
                        if callback:
                            callback(True, payload)
                            
                elif task_type == 'unlock':
                    success = self._send_unlock_request(uuid, payload)
                    if not success:
                        # ยิงปลดล็อกล้มเหลว ปล่อยให้หมดอายุตาม Lock Timeout
                        self.logger.warning(f"Failed to unlock player {uuid} via API. Lock will timeout eventually.")

                self.queue.task_done()
            except Exception as e:
                self.logger.error(f"Error in Sync Worker Loop: {e}")
                self.logger.error(traceback.format_exc())

    def _send_save_request(self, uuid: str, payload: dict) -> bool:
        """ส่งคำขออัปเดตข้อมูลผู้เล่นข้ามเซิร์ฟเวอร์"""
        url = f"{self.api_url}/api/player/{uuid}/save"
        headers = {"X-API-Key": self.api_key, "Content-Type": "application/json"}
        try:
            res = requests.post(url, json=payload, headers=headers, timeout=8)
            if res.status_code == 200:
                return True
            self.logger.error(f"API Save error {res.status_code}: {res.text}")
            return False
        except Exception as e:
            self.logger.error(f"HTTP Save request exception for {uuid}: {e}")
            return False

    def _send_unlock_request(self, uuid: str, payload: dict) -> bool:
        """ส่งคำขอปลดล็อกตัวละครของผู้เล่น"""
        url = f"{self.api_url}/api/player/{uuid}/unlock"
        headers = {"X-API-Key": self.api_key, "Content-Type": "application/json"}
        try:
            res = requests.post(url, json=payload, headers=headers, timeout=5)
            if res.status_code == 200:
                return True
            self.logger.error(f"API Unlock error {res.status_code}: {res.text}")
            return False
        except Exception as e:
            self.logger.error(f"HTTP Unlock request exception for {uuid}: {e}")
            return False

    def _write_local_fallback(self, uuid: str, payload: dict):
        """เขียนข้อมูลผู้เล่นเก็บลงไฟล์สำรองในเครื่องเซิร์ฟเวอร์"""
        try:
            self.fallback_dir.mkdir(parents=True, exist_ok=True)
            fallback_file = self.fallback_dir / f"{uuid}.json"
            
            # บันทึกข้อมูลและประทับเวลา
            fallback_data = {
                "timestamp": time.time(),
                "uuid": uuid,
                "payload": payload
            }
            
            # เขียนแบบ atomic โดยเขียนเป็น .tmp ก่อนแล้ว rename ป้องกันการแครชระหว่างเขียน
            tmp_file = self.fallback_dir / f"{uuid}.tmp"
            with open(tmp_file, 'w', encoding='utf-8') as f:
                json.dump(fallback_data, f, ensure_ascii=False, indent=2)
            
            if fallback_file.exists():
                fallback_file.unlink()
            tmp_file.rename(fallback_file)
            
            self.logger.info(f"Successfully wrote local fallback for {uuid} at {fallback_file}")
        except Exception as e:
            self.logger.critical(f"FATAL ERROR: Cannot write local fallback for player {uuid}: {e}")

    def shutdown(self):
        """หยุดการทำงานของ Worker Thread และประมวลผลงานค้างท่อทั้งหมดก่อนปิด"""
        self.logger.info("Stopping DataSync worker thread and flushing queue...")
        self.running = False
        # เคลียร์งานที่เหลือในคิวแบบ Synchronous เพื่อกันของหายตอนเซิร์ฟเวอร์ชัตดาวน์
        while not self.queue.empty():
            # ประมวลผลโดยตรงทีละงาน
            try:
                task = self.queue.get_nowait()
                task_type = task["type"]
                uuid = task["uuid"]
                payload = task["payload"]
                
                if task_type == 'save':
                    # เขียนเซฟลงไฟล์ fallback เลยเพื่อความรวดเร็วและปลอดภัยสูงสุดตอนชัตดาวน์
                    self.logger.info(f"Flushing: Saving player {uuid} data directly to fallback due to server shutdown.")
                    self._write_local_fallback(uuid, payload)
                elif task_type == 'unlock':
                    # ปลดล็อกแบบรวดเร็ว (ยิง HTTP สั้นๆ)
                    self._send_unlock_request(uuid, payload)
                    
                self.queue.task_done()
            except queue.Empty:
                break
            except Exception as e:
                self.logger.error(f"Error during queue flush: {e}")

# ----------------------------------------------------------------
# 4. ผู้จัดการระบบซิงค์ข้อมูล (Main Sync Manager)
# ----------------------------------------------------------------

class SyncManager:
    """ผู้จัดการสถาปัตยกรรมข้อมูลหลักและการเชื่อมต่อ API"""
    def __init__(self, plugin):
        self.plugin = plugin
        self.logger = plugin.logger
        
        # ดึงการตั้งค่าจาก config.json
        config = plugin.config
        self.api_url = config.get("api_url", "http://127.0.0.1:3000")
        self.api_key = config.get("api_key", "")
        self.server_id = config.get("server_id", "server_1")
        self.lock_timeout = config.get("lock_timeout_seconds", 300)
        
        # ตั้งค่าโฟลเดอร์ Fallback
        self.fallback_dir = Path(plugin.data_folder) / "fallbacks"
        self.fallback_dir.mkdir(parents=True, exist_ok=True)
        
        # สตาร์ทคิวเบื้องหลัง
        self.queue_processor = SyncQueueProcessor(
            api_url=self.api_url,
            api_key=self.api_key,
            fallback_dir=self.fallback_dir,
            logger=self.logger
        )

    def request_lock_and_load(self, uuid: str) -> dict:
        """
        ขอล็อกตัวละครและดึงข้อมูลจาก API (ทำงานแบบ Synchronous เพื่อกันของหาย)
        จะส่งกลับข้อมูลผู้เล่นและเวอร์ชัน หรือ None หากดึงล้มเหลว
        """
        headers = {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json"
        }
        
        # 1. ขอล็อกผู้เล่นก่อน (Atomic Operation)
        lock_url = f"{self.api_url}/api/player/{uuid}/lock"
        lock_body = {
            "server_id": self.server_id,
            "timeout_seconds": self.lock_timeout
        }
        
        try:
            self.logger.info(f"Attempting to lock player {uuid} via API...")
            lock_res = requests.post(lock_url, json=lock_body, headers=headers, timeout=5)
            
            if lock_res.status_code == 409:
                # โดนเซิร์ฟเวอร์อื่นล็อกอยู่
                self.logger.warning(f"Player {uuid} is locked by another server: {lock_res.json().get('locked_by')}")
                return {"status": "locked", "message": "บัญชีกำลังใช้งานในเซิร์ฟเวอร์อื่น"}
            elif lock_res.status_code != 200:
                self.logger.error(f"Lock API returned status code {lock_res.status_code}")
                return {"status": "error", "message": "ระบบล็อกฐานข้อมูลเกิดข้อผิดพลาด"}
                
        except Exception as e:
            self.logger.error(f"Exception during lock request for {uuid}: {e}")
            return {"status": "error", "message": "ไม่สามารถติดต่อฐานข้อมูลเพื่อจองล็อก"}

        # 2. เมื่อล็อกสำเร็จ ดึงข้อมูลผู้เล่นล่าสุด
        get_url = f"{self.api_url}/api/player/{uuid}"
        try:
            self.logger.info(f"Loading player data for {uuid}...")
            res = requests.get(get_url, headers=headers, timeout=5)
            
            if res.status_code == 200:
                return {
                    "status": "success",
                    "data": res.json().get("data")
                }
            elif res.status_code == 404:
                # ผู้เล่นใหม่ ไม่มีข้อมูล
                self.logger.info(f"No existing data found for new player {uuid}.")
                return {
                    "status": "new_player",
                    "data": {"version": 1}
                }
            else:
                self.logger.error(f"Get data API returned status code {res.status_code}")
                return {"status": "error", "message": "ไม่สามารถดึงข้อมูลผู้เล่นได้"}
                
        except Exception as e:
            self.logger.error(f"Exception during load request for {uuid}: {e}")
            return {"status": "error", "message": "เครือข่ายผิดพลาดระหว่างดึงข้อมูลผู้เล่น"}

    def queue_save_and_unlock(self, uuid: str, player_data: dict):
        """ส่งคำสั่งเซฟผู้เล่นและปลดล็อกแบบ Asynchronous เมื่อออกจากเซิร์ฟเวอร์"""
        payload = {
            "inventory": player_data["inventory"],
            "xp_level": player_data["xp_level"],
            "xp_progress": player_data["xp_progress"],
            "health": player_data["health"],
            "effects": player_data["effects"],
            "version": player_data["version"],
            "server_id": self.server_id
        }
        
        # 1. สั่งบันทึกข้อมูลก่อน
        def on_save_complete(success: bool, saved_payload: dict):
            # 2. ปลดล็อกตัวละครหลังจากบันทึกข้อมูลสำเร็จ (ไม่ว่าจะเซฟผ่าน API หรือลง Local Fallback)
            self.queue_processor.enqueue("unlock", uuid, {"server_id": self.server_id})

        self.queue_processor.enqueue("save", uuid, payload, on_save_complete)

    def queue_interval_save(self, uuid: str, player_data: dict, callback):
        """ส่งคำสั่งบันทึกข้อมูลแบบช่วงเวลา (Staggered Interval)"""
        payload = {
            "inventory": player_data["inventory"],
            "xp_level": player_data["xp_level"],
            "xp_progress": player_data["xp_progress"],
            "health": player_data["health"],
            "effects": player_data["effects"],
            "version": player_data["version"],
            "server_id": self.server_id
        }
        self.queue_processor.enqueue("save", uuid, payload, callback)

    def send_heartbeat(self, uuid: str) -> bool:
        """ส่งสัญญาณ Heartbeat ต่ออายุล็อก (ทำเบื้องหลังใน Task Scheduler)"""
        url = f"{self.api_url}/api/player/{uuid}/heartbeat"
        headers = {"X-API-Key": self.api_key, "Content-Type": "application/json"}
        body = {"server_id": self.server_id, "timeout_seconds": self.lock_timeout}
        try:
            res = requests.post(url, json=body, headers=headers, timeout=3)
            return res.status_code == 200
        except Exception:
            return False

    def release_all_server_locks(self) -> int:
        """สั่งปลดล็อกผู้เล่นทั้งหมดของเซิร์ฟเวอร์ตัวเอง (เรียกใช้ตอนปลั๊กอิน Enable)"""
        url = f"{self.api_url}/api/server/{self.server_id}/release-locks"
        headers = {"X-API-Key": self.api_key, "Content-Type": "application/json"}
        try:
            res = requests.post(url, headers=headers, timeout=10)
            if res.status_code == 200:
                released = res.json().get("released", 0)
                self.logger.info(f"Successfully released {released} leftover locks for server {self.server_id}")
                return released
            self.logger.error(f"Failed to release server locks. Status code: {res.status_code}")
        except Exception as e:
            self.logger.error(f"Error releasing server locks during startup: {e}")
        return 0

    def sync_local_fallbacks(self):
        """ตรวจหาไฟล์ Local Fallback และส่งขึ้นเซิร์ฟเวอร์หลัก (ทำงานเบื้องหลัง)"""
        if not self.fallback_dir.exists():
            return
        
        fallback_files = list(self.fallback_dir.glob("*.json"))
        if not fallback_files:
            return
            
        self.logger.info(f"Found {len(fallback_files)} local fallback files. Attempting to sync...")
        
        headers = {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json"
        }
        
        for file_path in fallback_files:
            try:
                uuid = file_path.stem
                with open(file_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                
                payload = data.get("payload")
                if not payload:
                    file_path.unlink()
                    continue
                
                # ลองยิงอัปโหลดขึ้น API
                url = f"{self.api_url}/api/player/{uuid}/save"
                res = requests.post(url, json=payload, headers=headers, timeout=8)
                
                # โค้ด 200 = สำเร็จ, โค้ด 409 = เวอร์ชันใน DB นำไปแล้ว (ซิงค์ซ้ำ ซิงค์ซ้อน) ปล่อยผ่านและลบไฟล์ทิ้งได้เลย
                if res.status_code in [200, 409]:
                    file_path.unlink()
                    self.logger.info(f"Synced and deleted local fallback file for {uuid}")
                    
                    # ปลดล็อกให้ผู้เล่นเผื่อล็อกค้างอยู่
                    unlock_url = f"{self.api_url}/api/player/{uuid}/unlock"
                    requests.post(unlock_url, json={"server_id": self.server_id}, headers=headers, timeout=4)
                else:
                    self.logger.warning(f"Could not sync fallback file for {uuid}. API returned {res.status_code}. Will retry next loop.")
            except Exception as e:
                self.logger.error(f"Error syncing local fallback file {file_path.name}: {e}")

    def shutdown(self):
        """เคลียร์คิวและทรัพยากรตอนปิดปลั๊กอิน"""
        self.queue_processor.shutdown()
