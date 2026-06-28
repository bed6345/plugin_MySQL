const express = require('express');
const mysql = require('mysql2/promise');
require('dotenv').config();

const app = express();
app.use(express.json());

const PORT = process.env.PORT || 3000;
const API_KEY = process.env.API_KEY || 'default_secret_key';

// ----------------------------------------------------
// 1. Database Connection Pool Setup
// ----------------------------------------------------
const pool = mysql.createPool({
    host: process.env.DB_HOST || 'localhost',
    user: process.env.DB_USER || 'root',
    password: process.env.DB_PASSWORD || '',
    database: process.env.DB_NAME || 'minecraft_sync',
    waitForConnections: true,
    connectionLimit: 10,
    queueLimit: 0
});

// ตรวจสอบการเชื่อมต่อฐานข้อมูลตอนเริ่มต้น
pool.query('SELECT 1')
    .then(() => console.log('Successfully connected to MySQL Database Pool.'))
    .catch((err) => {
        console.error('Fatal Error: Cannot connect to MySQL Database!', err);
        process.exit(1);
    });

// ----------------------------------------------------
// 2. Authentication Middleware (API Key Check)
// ----------------------------------------------------
const authenticateAPIKey = (req, res, next) => {
    const requestKey = req.header('X-API-Key');
    if (!requestKey || requestKey !== API_KEY) {
        return res.status(401).json({
            success: false,
            message: 'Unauthorized: Invalid or missing X-API-Key header'
        });
    }
    next();
};

app.use(authenticateAPIKey);

// ----------------------------------------------------
// 3. API Endpoints
// ----------------------------------------------------

/**
 * GET /api/player/:uuid
 * ดึงข้อมูลผู้เล่นล่าสุด
 */
app.get('/api/player/:uuid', async (req, res) => {
    const { uuid } = req.params;
    try {
        const [rows] = await pool.query('SELECT * FROM player_data WHERE uuid = ?', [uuid]);
        if (rows.length === 0) {
            return res.status(404).json({
                success: false,
                message: 'Player not found'
            });
        }
        res.json({
            success: true,
            data: {
                uuid: rows[0].uuid,
                inventory: typeof rows[0].inventory === 'string' ? JSON.parse(rows[0].inventory) : rows[0].inventory,
                xp_level: rows[0].xp_level,
                xp_progress: rows[0].xp_progress,
                health: rows[0].health,
                effects: typeof rows[0].effects === 'string' ? JSON.parse(rows[0].effects) : rows[0].effects,
                version: rows[0].version,
                locked: rows[0].locked === 1,
                locked_by_server: rows[0].locked_by_server,
                lock_expires_at: rows[0].lock_expires_at
            }
        });
    } catch (error) {
        console.error(`[Error GET /api/player/${uuid}]:`, error);
        res.status(500).json({ success: false, message: 'Internal server error', error: error.message });
    }
});

/**
 * POST /api/player/:uuid/lock
 * ขอจองล็อกผู้เล่น (Atomic Operation)
 */
app.post('/api/player/:uuid/lock', async (req, res) => {
    const { uuid } = req.params;
    const { server_id, timeout_seconds = 300 } = req.body;

    if (!server_id) {
        return res.status(400).json({ success: false, message: 'Missing server_id in request body' });
    }

    try {
        // 1. ตรวจสอบและสร้างผู้เล่นใหม่ด้วยสิทธิ์ปลดล็อกเริ่มต้น (locked = 0) ถ้ายังไม่มีในฐานข้อมูล
        await pool.query(
            `INSERT INTO player_data (uuid, inventory, effects, xp_level, xp_progress, health, version, locked)
             VALUES (?, '{}', '[]', 0, 0.0, 20.0, 1, 0)
             ON DUPLICATE KEY UPDATE uuid = uuid`,
            [uuid]
        );

        // 2. ขอจองล็อกแบบ Atomic
        // เงื่อนไขการล็อกสำเร็จ: (ไม่ได้ล็อกอยู่) หรือ (ล็อกหมดอายุแล้ว) หรือ (ถูกล็อกโดยเซิร์ฟเวอร์ตัวเองอยู่แล้วเพื่อต่ออายุ)
        const [result] = await pool.query(
            `UPDATE player_data
             SET locked = 1,
                 locked_by_server = ?,
                 lock_expires_at = DATE_ADD(NOW(), INTERVAL ? SECOND)
             WHERE uuid = ?
               AND (locked = 0 OR lock_expires_at < NOW() OR locked_by_server = ?)`,
            [server_id, timeout_seconds, uuid, server_id]
        );

        if (result.affectedRows > 0) {
            console.log(`[Lock Success]: Player ${uuid} locked by server [${server_id}] for ${timeout_seconds}s`);
            return res.json({
                success: true,
                message: 'Lock acquired successfully'
            });
        }

        // 3. หากล็อกไม่สำเร็จ แสดงว่าเซิร์ฟเวอร์อื่นล็อกอยู่และยังไม่หมดอายุ
        const [currentLock] = await pool.query(
            'SELECT locked_by_server, lock_expires_at FROM player_data WHERE uuid = ?',
            [uuid]
        );

        res.status(409).json({
            success: false,
            message: 'Player is currently locked by another server',
            locked_by: currentLock[0]?.locked_by_server,
            expires_at: currentLock[0]?.lock_expires_at
        });

    } catch (error) {
        console.error(`[Error LOCK /api/player/${uuid}]:`, error);
        res.status(500).json({ success: false, message: 'Internal server error', error: error.message });
    }
});

/**
 * POST /api/player/:uuid/unlock
 * ปลดล็อกตัวผู้เล่น (เฉพาะเซิร์ฟเวอร์ที่ถือสิทธิ์อยู่)
 */
app.post('/api/player/:uuid/unlock', async (req, res) => {
    const { uuid } = req.params;
    const { server_id } = req.body;

    if (!server_id) {
        return res.status(400).json({ success: false, message: 'Missing server_id in request body' });
    }

    try {
        const [result] = await pool.query(
            `UPDATE player_data
             SET locked = 0,
                 locked_by_server = NULL,
                 lock_expires_at = NULL
             WHERE uuid = ? AND locked_by_server = ?`,
            [uuid, server_id]
        );

        if (result.affectedRows > 0) {
            console.log(`[Unlock Success]: Player ${uuid} unlocked by server [${server_id}]`);
            return res.json({ success: true, message: 'Unlocked successfully' });
        }

        res.status(403).json({
            success: false,
            message: 'Failed to unlock. Player is either not locked or locked by another server'
        });
    } catch (error) {
        console.error(`[Error UNLOCK /api/player/${uuid}]:`, error);
        res.status(500).json({ success: false, message: 'Internal server error', error: error.message });
    }
});

/**
 * POST /api/player/:uuid/heartbeat
 * ต่ออายุการล็อก (Keep-alive) ระหว่างที่ออฟไลน์อยู่
 */
app.post('/api/player/:uuid/heartbeat', async (req, res) => {
    const { uuid } = req.params;
    const { server_id, timeout_seconds = 120 } = req.body;

    if (!server_id) {
        return res.status(400).json({ success: false, message: 'Missing server_id in request body' });
    }

    try {
        const [result] = await pool.query(
            `UPDATE player_data
             SET lock_expires_at = DATE_ADD(NOW(), INTERVAL ? SECOND)
             WHERE uuid = ? AND locked = 1 AND locked_by_server = ?`,
            [timeout_seconds, uuid, server_id]
        );

        if (result.affectedRows > 0) {
            return res.json({ success: true, message: 'Lock heartbeat updated successfully' });
        }

        res.status(404).json({
            success: false,
            message: 'Failed to update heartbeat. Player is not locked by this server or lock has expired'
        });
    } catch (error) {
        console.error(`[Error HEARTBEAT /api/player/${uuid}]:`, error);
        res.status(500).json({ success: false, message: 'Internal server error', error: error.message });
    }
});

/**
 * POST /api/player/:uuid/save
 * อัปเดตข้อมูลผู้เล่นพร้อมระบบกันข้อมูลทับซ้อน (Optimistic Locking)
 */
app.post('/api/player/:uuid/save', async (req, res) => {
    const { uuid } = req.params;
    const {
        inventory,
        xp_level,
        xp_progress,
        health,
        effects,
        version,
        server_id
    } = req.body;

    // ตรวจสอบพารามิเตอร์ที่จำเป็น
    if (inventory === undefined || xp_level === undefined || xp_progress === undefined || health === undefined || effects === undefined || version === undefined || !server_id) {
        return res.status(400).json({ success: false, message: 'Missing required fields in request body' });
    }

    try {
        // 1. ดึงข้อมูลเวอร์ชันปัจจุบันจาก DB
        const [rows] = await pool.query('SELECT version, locked_by_server, locked FROM player_data WHERE uuid = ?', [uuid]);

        if (rows.length === 0) {
            // กรณีไม่มีผู้เล่นคนนี้อยู่เลย (เกิดน้อยมากเนื่องจากระบบล็อกสร้างแถวเริ่มต้นไว้แล้ว)
            // ให้เพิ่มข้อมูลเข้าไปด้วย version = 1
            await pool.query(
                `INSERT INTO player_data (uuid, inventory, xp_level, xp_progress, health, effects, version, locked, locked_by_server)
                 VALUES (?, ?, ?, ?, ?, ?, 1, 1, ?)`,
                [
                    uuid,
                    typeof inventory === 'string' ? inventory : JSON.stringify(inventory),
                    xp_level,
                    xp_progress,
                    health,
                    typeof effects === 'string' ? effects : JSON.stringify(effects),
                    server_id
                ]
            );
            console.log(`[Save Inserted]: Created record for player ${uuid} (version 1)`);
            return res.json({ success: true, version: 1, message: 'Data saved successfully (inserted)' });
        }

        const dbVersion = rows[0].version;
        const lockedBy = rows[0].locked_by_server;
        const isLocked = rows[0].locked;

        // 2. ตรวจสอบสิทธิ์ว่ายังคงถูกล็อกโดยเซิร์ฟเวอร์เดิมหรือไม่ เพื่อความปลอดภัย
        if (isLocked && lockedBy !== server_id) {
             return res.status(403).json({
                 success: false,
                 message: `Forbidden: Player is locked by another server [${lockedBy}]`
             });
        }

        // 3. ตรวจสอบเวอร์ชันป้องกันเซฟเก่าทับเซฟใหม่
        if (dbVersion !== version) {
            return res.status(409).json({
                success: false,
                message: `Version conflict: Client version (${version}) does not match Database version (${dbVersion})`
            });
        }

        // 4. ทำการอัปเดตข้อมูลและเพิ่มตัวเลขเวอร์ชัน (+1)
        const [result] = await pool.query(
            `UPDATE player_data
             SET inventory = ?,
                 xp_level = ?,
                 xp_progress = ?,
                 health = ?,
                 effects = ?,
                 version = version + 1
             WHERE uuid = ? AND version = ?`,
            [
                typeof inventory === 'string' ? inventory : JSON.stringify(inventory),
                xp_level,
                xp_progress,
                health,
                typeof effects === 'string' ? effects : JSON.stringify(effects),
                uuid,
                version
            ]
        );

        if (result.affectedRows > 0) {
            const nextVersion = version + 1;
            console.log(`[Save Success]: Saved data for player ${uuid} (updated version to ${nextVersion})`);
            return res.json({
                success: true,
                version: nextVersion,
                message: 'Data saved successfully'
            });
        }

        // ป้องกันกรณีอัปเดตล้มเหลวแบบไม่ทราบสาเหตุ
        res.status(500).json({ success: false, message: 'Database update failed' });

    } catch (error) {
        console.error(`[Error SAVE /api/player/${uuid}]:`, error);
        res.status(500).json({ success: false, message: 'Internal server error', error: error.message });
    }
});

/**
 * POST /api/server/:server_id/release-locks
 * ปลดล็อกผู้เล่นทุกคนที่ล็อกอินในเซิร์ฟเวอร์นี้ (ใช้ตอนสตาร์ทเซิร์ฟเวอร์ใหม่)
 */
app.post('/api/server/:server_id/release-locks', async (req, res) => {
    const { server_id } = req.params;

    try {
        const [result] = await pool.query(
            `UPDATE player_data
             SET locked = 0,
                 locked_by_server = NULL,
                 lock_expires_at = NULL
             WHERE locked_by_server = ?`,
            [server_id]
        );

        console.log(`[Server Startup Release]: Released ${result.affectedRows} locks for server [${server_id}]`);
        res.json({
            success: true,
            released: result.affectedRows,
            message: `Successfully released all locks for server: ${server_id}`
        });
    } catch (error) {
        console.error(`[Error RELEASE LOCKS for server ${server_id}]:`, error);
        res.status(500).json({ success: false, message: 'Internal server error', error: error.message });
    }
});

// ----------------------------------------------------
// 4. Start Server
// ----------------------------------------------------
app.listen(PORT, () => {
    console.log(`Minecraft Bedrock Sync API server is running on port ${PORT}`);
});
