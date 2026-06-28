import random
import time
import threading
from pathlib import Path
from endstone.plugin import Plugin
from endstone_data_sync.sync_manager import SyncManager, serialize_inventory, serialize_effects
from endstone_data_sync.listener import PlayerListener

class DataSyncPlugin(Plugin):
    def __init__(self):
        super().__init__()
        self.sync_manager = None
        self.listener = None
        
        # ถังเก็บตัวแปรชั่วคราวของผู้เล่นออนไลน์
        self.player_versions = {}      # UUID -> current db version
        self.player_last_save = {}     # UUID -> timestamp of last save
        self.player_last_data = {}     # UUID -> dict (serialized state) for dirty check

    def on_load(self):
        self.logger.info("Loading Endstone DataSync Plugin...")

    def on_enable(self):
        self.logger.info("Enabling Endstone DataSync Plugin...")
        
        # 1. โหลดการตั้งค่าเริ่มต้นและบันทึกทรัพยากร
        self.save_default_config()
        
        # 2. เริ่มทำงานผู้จัดการการเชื่อมต่อ
        self.sync_manager = SyncManager(self)
        
        # 3. ปลดล็อกผู้เล่นตกค้างที่ค้างมาจากรอบเซิร์ฟเวอร์แครช
        released_locks = self.sync_manager.release_all_server_locks()
        self.logger.info(f"Released {released_locks} leftover locks on startup.")
        
        # 4. ลงทะเบียนตัวดักฟัง Event (Listener)
        self.listener = PlayerListener(self)
        self.register_events(self.listener)
        
        # 5. ตั้งเวลา Scheduler ทำงานเบื้องหลัง
        # อัตราการรัน: 20 ticks = 1 วินาที
        
        # A. ตัวบันทึกข้อมูลแบบ Staggered Save ทุกๆ 10 วินาที (200 Ticks)
        self.server.scheduler.run_task(self, self._staggered_save_loop, delay=200, period=200)
        
        # B. ส่ง Heartbeat ต่ออายุการล็อก ทุกๆ 60 วินาที (1200 Ticks)
        self.server.scheduler.run_task(self, self._heartbeat_loop, delay=1200, period=1200)
        
        # C. ลูปดึงไฟล์ตกค้างจาก Local Fallback อัปขึ้นฐานข้อมูล ทุกๆ 30 วินาที (600 Ticks)
        self.server.scheduler.run_task(self, self._fallback_sync_loop, delay=600, period=600)

    def on_disable(self):
        self.logger.info("Disabling Endstone DataSync Plugin...")
        if self.sync_manager:
            self.sync_manager.shutdown()

    def _staggered_save_loop(self):
        """ลูปสำหรับตรวจสอบและสั่งบันทึกผู้เล่นแบบกระจายช่วงเวลา (Staggered Interval Save)"""
        now = time.time()
        online_players = self.server.online_players
        save_interval = self.config.get("save_interval_seconds", 120)
        
        for player in online_players:
            uuid = str(player.unique_id)
            
            # หากผู้เล่นคนนี้เพิ่งเข้ามาเล่นและยังไม่มีประวัติในระบบพักข้อมูล
            if uuid not in self.player_last_save:
                # สุ่มเวลาบันทึกเริ่มต้นย้อนหลัง เพื่อไม่ให้เซฟผู้เล่นทุกคนพร้อมกัน
                self.player_last_save[uuid] = now - random.randint(0, max(1, save_interval - 10))
                continue
                
            # ตรวจสอบว่าครบรอบเวลาบันทึกหรือยัง
            if now - self.player_last_save[uuid] >= save_interval:
                self._process_interval_save(player)

    def _process_interval_save(self, player):
        """ดำเนินการดึงข้อมูล เปรียบเทียบ dirty check และสั่งบันทึกถ้ามีการเปลี่ยนแปลง"""
        uuid = str(player.unique_id)
        now = time.time()
        
        try:
            # 1. ดึงข้อมูลปัจจุบันของผู้เล่น
            current_state = {
                "inventory": serialize_inventory(player),
                "xp_level": int(player.exp_level),
                "xp_progress": float(player.exp_progress),
                "health": float(player.health),
                "effects": serialize_effects(player)
            }
            
            # 2. ทำ Dirty Check เปรียบเทียบข้อมูลก่อนหน้า
            last_state = self.player_last_data.get(uuid)
            if last_state == current_state:
                # ข้อมูลไม่เปลี่ยนแปลง ข้ามการส่ง HTTP Request (ประหยัดแบนด์วิดท์เซิร์ฟเวอร์)
                self.logger.info(f"Skipping interval save for {player.name} (no changes detected - dirty check).")
                self.player_last_save[uuid] = now
                return
                
            # 3. เตรียมส่งข้อมูลไปบันทึก
            client_version = self.player_versions.get(uuid, 1)
            payload = current_state.copy()
            payload["version"] = client_version
            
            # โคลนตัวแปรไว้เพื่อเป็นฐานอ้างอิงตอนบันทึกสำเร็จ
            self.logger.info(f"Enqueuing interval save for player {player.name}...")
            
            def on_save_callback(success: bool, saved_payload: dict):
                if success:
                    # อัปเดตเวอร์ชันและข้อมูลล่าสุด
                    self.player_versions[uuid] = client_version + 1
                    self.player_last_data[uuid] = current_state
                    self.player_last_save[uuid] = time.time()
                    self.logger.info(f"Interval save completed for player {player.name}.")
                else:
                    # หากล้มเหลว (เช่น เขียนลง local fallback)
                    # เราจะไม่แก้ตัวแปรเวอร์ชัน เพื่อให้ตอนดึงข้อมูลกลับมาซิงค์ในรอบถัดไปใช้เลขเวอร์ชันเดิมเช็ค
                    self.player_last_save[uuid] = time.time()

            self.sync_manager.queue_interval_save(uuid, payload, on_save_callback)
            
        except Exception as e:
            self.logger.error(f"Error during interval save process for player {player.name}: {e}")

    def _heartbeat_loop(self):
        """ส่งสัญญาณ Keep-alive ให้เซิร์ฟเวอร์ API ต่ออายุการจองล็อกตัวผู้เล่นป้องกัน Deadlock"""
        online_players = self.server.online_players
        if not online_players:
            return
            
        # ทำงานแบบเบื้องหลังไม่ให้กระทบ Main Thread เกม
        def task():
            for player in online_players:
                uuid = str(player.unique_id)
                self.sync_manager.send_heartbeat(uuid)
                
        threading.Thread(target=task, name="Heartbeat-Thread", daemon=True).start()

    def _fallback_sync_loop(self):
        """สแกนและส่งข้อมูลที่ติดค้างอยู่ในโฟลเดอร์ Fallback ขึ้น API"""
        # ทำงานแบบเบื้องหลัง (Async)
        threading.Thread(
            target=self.sync_manager.sync_local_fallbacks,
            name="FallbackSync-Thread",
            daemon=True
        ).start()
