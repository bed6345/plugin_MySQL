import random
import time
from endstone.event import event_handler, PlayerLoginEvent, PlayerJoinEvent, PlayerQuitEvent
from endstone_data_sync.sync_manager import (
    deserialize_inventory, 
    deserialize_effects, 
    serialize_inventory, 
    serialize_effects
)

class PlayerListener:
    def __init__(self, plugin):
        self.plugin = plugin
        self.logger = plugin.logger
        self.sync_manager = plugin.sync_manager
        
        # ตัวแปรพักข้อมูลชั่วคราวระหว่างช่วง Pre-login (Login) และ Post-login (Join)
        self.temp_join_data = {} # UUID -> loaded data dict

    @event_handler
    def on_player_login(self, event: PlayerLoginEvent):
        """
        Event stage 1: เกิดขึ้นเมื่อผู้เล่นพยายามล็อกอินเข้ามา
        เราจะตรวจสอบการจองล็อกตัวละครและดึงข้อมูลจากฐานข้อมูลผ่าน API แบบ Synchronous
        หาก API ล่มหรือผู้เล่นถูกเซิร์ฟเวอร์อื่นล็อกอยู่ จะ Disallow ทันทีเพื่อกันของหาย
        """
        player = event.player
        uuid = str(player.unique_id)
        
        self.logger.info(f"Player {player.name} ({uuid}) is logging in. Requesting lock and loading data...")
        
        # 1. ร้องขอล็อกตัวละครและดึงข้อมูล
        result = self.sync_manager.request_lock_and_load(uuid)
        
        status = result.get("status")
        if status in ["locked", "error"]:
            # ไม่สามารถล็อกอินได้
            event.kick_message = result.get("message", "ระบบฐานข้อมูลไม่พร้อมให้บริการ")
            event.is_cancelled = True
            self.logger.warning(f"Disallowed login for {player.name}: {event.kick_message}")
            return
            
        # 2. หากสำเร็จ พักข้อมูลเอาไว้เพื่อรอใส่ตัวละครตอน Join Event
        loaded_data = result.get("data", {})
        self.temp_join_data[uuid] = loaded_data
        
        # อัปเดตข้อมูลรุ่นข้อมูลปัจจุบัน (version) ในตัวปลั๊กอิน
        version = loaded_data.get("version", 1)
        self.plugin.player_versions[uuid] = version
        self.logger.info(f"Lock acquired. Player {player.name} verified (data version: {version})")

    @event_handler
    def on_player_join(self, event: PlayerJoinEvent):
        """
        Event stage 2: เกิดขึ้นเมื่อผู้เล่นโหลดเข้าตัวเกมเสร็จสมบูรณ์แล้ว
        เราจะนำข้อมูลที่พักไว้จาก Login Event มาใส่ตัวละครอย่างปลอดภัย (เกราะ, HP, XP, เอฟเฟกต์)
        """
        player = event.player
        uuid = str(player.unique_id)
        now = time.time()
        
        # ป้องกันกรณีพิเศษที่ผ่าน Login Event มาได้แต่ไม่มีข้อมูลพักไว้ (ระบบข้ามด่าน)
        if uuid not in self.temp_join_data:
            self.logger.critical(f"Security Warning: Player {player.name} joined without load data! Kicking immediately to prevent data overwrite.")
            player.kick("ความปลอดภัยล้มเหลว: ไม่พบข้อมูลตัวละครตอนเชื่อมต่อ")
            return
            
        data = self.temp_join_data.pop(uuid)
        
        try:
            # 1. คืนค่าพลังชีวิต (Health)
            # Endstone กำหนดให้ health เป็น int (รับ SupportsInt) ต้องแปลงจากค่า FLOAT ใน DB เป็น int ก่อน
            if "health" in data:
                player.health = int(round(float(data["health"])))
                
            # 2. คืนค่า XP
            if "xp_level" in data:
                player.exp_level = int(data["xp_level"])
            if "xp_progress" in data:
                player.exp_progress = float(data["xp_progress"])
                
            # 3. คืนค่าสิ่งของ (Inventory)
            if "inventory" in data:
                deserialize_inventory(player, data["inventory"])
                
            # 4. คืนค่า Potion Effects
            if "effects" in data:
                deserialize_effects(player, data["effects"])
                
            # 5. เก็บข้อมูลดั้งเดิมไว้ทำ Dirty check ตรวจความเปลี่ยนของสิ่งของ
            self.plugin.player_last_data[uuid] = {
                "inventory": serialize_inventory(player),
                "xp_level": int(player.exp_level),
                "xp_progress": float(player.exp_progress),
                "health": float(player.health),
                "effects": serialize_effects(player)
            }
            
            # 6. สุ่มตั้งเวลาทำ Staggered Save
            save_interval = self.plugin.config.get("save_interval_seconds", 120)
            self.plugin.player_last_save[uuid] = now - random.randint(0, max(1, save_interval - 10))
            
            self.logger.info(f"Successfully loaded and applied data for player {player.name}.")
            
        except Exception as e:
            self.logger.error(f"Fatal error applying data to player {player.name}: {e}")
            player.kick("ระบบเกิดข้อผิดพลาดในการโหลดข้อมูลตัวละคร")

    @event_handler
    def on_player_quit(self, event: PlayerQuitEvent):
        """
        Event stage 3: เกิดขึ้นเมื่อผู้เล่นตัดการเชื่อมต่อออกจากเซิร์ฟเวอร์
        เราจะทำการดึงข้อมูลล่าสุด บันทึกข้อมูลขึ้นฐานข้อมูล และขอยกเลิกล็อกผ่าน API แบบ Asynchronous
        หาก API ล่ม ระบบจะเขียนลง local fallback ไฟล์อัตโนมัติ
        """
        player = event.player
        uuid = str(player.unique_id)
        
        self.logger.info(f"Player {player.name} left the server. Initiating quit save...")
        
        # ลบข้อมูลที่พักใน Login (ถ้ามีกรณีค้าง)
        if uuid in self.temp_join_data:
            self.temp_join_data.pop(uuid)
            
        try:
            # ดึงข้อมูลผู้เล่นปัจจุบันเพื่อส่งเซิฟ
            current_state = {
                "inventory": serialize_inventory(player),
                "xp_level": int(player.exp_level),
                "xp_progress": float(player.exp_progress),
                "health": float(player.health),
                "effects": serialize_effects(player)
            }
            
            # ดึงเลขเวอร์ชันปัจจุบัน
            client_version = self.plugin.player_versions.get(uuid, 1)
            
            # เตรียมส่งบันทึกและขอยกเลิกล็อก
            payload = current_state.copy()
            payload["version"] = client_version
            
            # ส่งคิวทำงานเบื้องหลัง
            self.sync_manager.queue_save_and_unlock(uuid, payload)
            
        except Exception as e:
            self.logger.error(f"Error initiating quit save for player {player.name}: {e}")
        finally:
            # ล้างประวัติเก็บข้อมูลในปลั๊กอิน
            self.plugin.player_versions.pop(uuid, None)
            self.plugin.player_last_save.pop(uuid, None)
            self.plugin.player_last_data.pop(uuid, None)
