# Endstone Cross-Server Data Sync Plugin

ปลั๊กอินสำหรับระบบซิงค์ข้อมูลผู้เล่น (Inventory, XP, HP, Potion Effects) ข้ามเซิร์ฟเวอร์ Minecraft Bedrock โดยทำงานร่วมกับ Node.js + Express API และ MySQL Database

## การติดตั้งสำหรับใช้งานจริง (Production Deployment)

1. คัดลอกไฟล์ Wheel ที่ผ่านการคอมไพล์แล้วจากโฟลเดอร์ `dist/`:
   - `endstone_data_sync-1.0.0-py3-none-any.whl`
2. ทำการติดตั้งปลั๊กอินในเซิร์ฟเวอร์เกมผ่าน Python pip:
   ```bash
   pip install endstone_data_sync-1.0.0-py3-none-any.whl
   ```
3. กำหนดการเชื่อมต่อ API ในไฟล์ `config.toml` ที่ถูกสร้างไว้ที่ `plugins/data_sync/config.toml` (อย่าลืมตั้ง `server_id` ให้ไม่ซ้ำกันในแต่ละเซิร์ฟเวอร์)
4. สตาร์ทเซิร์ฟเวอร์ Endstone เพื่อเริ่มใช้งานระบบซิงค์ข้อมูลข้ามเซิร์ฟเวอร์

## การพัฒนาและปรับแต่งโค้ด (Development)

หากต้องการแก้ไขโค้ดและทดสอบสดบนเซิร์ฟเวอร์ทดสอบ แนะนำให้ติดตั้งแบบ Editable Mode:
```bash
pip install -e .
```
เมื่อแก้ไขโค้ดเรียบร้อย สามารถเรียกใช้คำสั่ง `/reload` ในเกมเพื่อโหลดระบบใหม่โดยไม่ต้องรีสตาร์ทเซิร์ฟเวอร์หลัก
