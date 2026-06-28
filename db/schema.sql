-- สร้างตารางเก็บข้อมูลผู้เล่นและระบบล็อกข้ามเซิร์ฟเวอร์
CREATE TABLE IF NOT EXISTS `player_data` (
    `uuid` VARCHAR(36) NOT NULL COMMENT 'UUID ของผู้เล่น Minecraft Bedrock',
    `inventory` JSON NOT NULL COMMENT 'ข้อมูลของในตัวผู้เล่น เกราะ และ Offhand ในรูปแบบ JSON',
    `xp_level` INT NOT NULL DEFAULT 0 COMMENT 'เลเวล XP ของผู้เล่น',
    `xp_progress` FLOAT NOT NULL DEFAULT 0.0 COMMENT 'ความคืบหน้าของเลเวลปัจจุบัน (0.0 ถึง 1.0)',
    `health` FLOAT NOT NULL DEFAULT 20.0 COMMENT 'พลังชีวิตปัจจุบันของผู้เล่น',
    `effects` JSON NOT NULL COMMENT 'สถานะ Potion Effects ที่ใช้งานอยู่',
    `version` INT NOT NULL DEFAULT 1 COMMENT 'เวอร์ชันของข้อมูลผู้เล่น (ใช้สำหรับ Optimistic Concurrency Control)',
    `locked` TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'สถานะการล็อกห้องเครื่อง: 1 = ล็อกอยู่, 0 = ว่าง',
    `locked_by_server` VARCHAR(50) DEFAULT NULL COMMENT 'ID เซิร์ฟเวอร์ที่กำลังล็อกผู้เล่นนี้อยู่',
    `lock_expires_at` TIMESTAMP NULL DEFAULT NULL COMMENT 'เวลาที่สิทธิ์การล็อกนี้จะหมดอายุ',
    `updated_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT 'บันทึกเวลาอัปเดตล่าสุด',
    PRIMARY KEY (`uuid`),
    INDEX `idx_server_lock` (`locked_by_server`),
    INDEX `idx_lock_status` (`locked`, `lock_expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='ตารางซิงค์ข้อมูลผู้เล่นและจัดการเซิร์ฟเวอร์ล็อก';
