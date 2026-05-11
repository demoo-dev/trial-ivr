#!/usr/bin/env python3
import sqlite3

conn = sqlite3.connect('/opt/trial-ccaas/bot.db')
cursor = conn.cursor()

# Check if custom_data exists
cursor.execute("PRAGMA table_info(leads)")
cols = [row[1] for row in cursor.fetchall()]

if 'custom_data' not in cols:
    print("Adding custom_data column...")
    cursor.execute("ALTER TABLE leads ADD COLUMN custom_data TEXT")
    conn.commit()
    print("✅ custom_data column added")
else:
    print("✅ custom_data column already exists")

conn.close()
