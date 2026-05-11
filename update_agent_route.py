#!/usr/bin/env python3
"""Update agent route to R on the VPS"""
import sqlite3

conn = sqlite3.connect('bot.db')
cursor = conn.cursor()

# Check current route
cursor.execute("SELECT telegram_id, username, route FROM agents WHERE telegram_id=5087480095")
before = cursor.fetchone()
print(f"Before: {before}")

# Update to route R
cursor.execute("UPDATE agents SET route='R' WHERE telegram_id=5087480095")
conn.commit()

# Verify
cursor.execute("SELECT telegram_id, username, route FROM agents WHERE telegram_id=5087480095")
after = cursor.fetchone()
print(f"After: {after}")

conn.close()
print("\n✓ Agent route updated to R (red-trunk: 134.209.213.119)")
