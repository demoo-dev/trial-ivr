#!/usr/bin/env python3
"""
Simple IVR Menu Creator

Creates an IVR menu with proper DTMF mappings for campaigns.
"""

import asyncio
import json
import os
import sys
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, ".")

from bot.database import init_db, get_session
from bot.encryption import init_encryption
from bot.models import IVRMenu
from sqlalchemy import select


async def create_campaign_ivr_menu():
    """Create a simple campaign IVR menu."""
    print("=" * 70)
    print("CAMPAIGN IVR MENU CREATOR")
    print("=" * 70)
    print()

    # Initialize
    encryption_key = os.getenv("ENCRYPTION_KEY")
    file_encryption_key = os.getenv("FILE_ENCRYPTION_KEY")
    if encryption_key and file_encryption_key:
        init_encryption(encryption_key, file_encryption_key)
    
    db_url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///bot.db")
    await init_db(db_url)

    # Menu configuration
    menu_id = "campaign_press1_menu"
    menu_name = "Campaign Press 1 Menu"
    
    # IVR steps with DTMF mappings
    steps = [
        {
            "audio_file": "sound:custom/tts_85a58baf-93ab-4cec-a6c9-e67b3f9d723a_20260430_152408",
            "valid_digits": {
                "1": {
                    "action_type": "transfer_to_agent",
                    "target": "1"  # Campaign ID
                }
            },
            "timeout_seconds": 15,
            "max_retries": 3,
            "input_type": "dtmf"
        }
    ]
    
    steps_json = json.dumps(steps)
    
    print(f"Creating IVR Menu:")
    print(f"  Menu ID: {menu_id}")
    print(f"  Name: {menu_name}")
    print(f"  DTMF Mapping: Press 1 → Transfer to Agent")
    print(f"  Timeout: 15 seconds")
    print(f"  Max Retries: 3")
    print()

    async with get_session() as session:
        # Check if menu already exists
        result = await session.execute(
            select(IVRMenu).where(IVRMenu.menu_id == menu_id)
        )
        existing = result.scalar_one_or_none()
        
        if existing:
            print(f"⚠️  Menu '{menu_id}' already exists. Updating...")
            existing.name = menu_name
            existing.steps_json = steps_json
            await session.commit()
            print(f"✅ Menu updated successfully!")
        else:
            print(f"Creating new menu...")
            menu = IVRMenu(
                menu_id=menu_id,
                name=menu_name,
                steps_json=steps_json,
                created_by=int(os.getenv("SUPER_ADMIN_ID", 0))
            )
            session.add(menu)
            await session.commit()
            print(f"✅ Menu created successfully!")
    
    print()
    print("=" * 70)
    print("NEXT STEPS:")
    print("=" * 70)
    print()
    print("1. The IVR menu is now available in your bot")
    print("2. To use it with your campaign:")
    print("   - Go to Campaign Management → Edit Campaign")
    print("   - Select Campaign ID 1")
    print("   - Update IVR Prompt to use this menu")
    print()
    print("3. Or update the campaign directly:")
    print("   - Run: python update_campaign_ivr.py")
    print()
    print("DTMF Behavior:")
    print("  • When a lead answers, they hear the audio prompt")
    print("  • If they press 1, they are transferred to an agent")
    print("  • If no response after 15 seconds, prompt replays (up to 3 times)")
    print("  • After 3 retries with no response, call ends")
    print()


if __name__ == "__main__":
    asyncio.run(create_campaign_ivr_menu())
