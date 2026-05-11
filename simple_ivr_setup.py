#!/usr/bin/env python3
"""
Simple IVR Setup for Campaigns

This script sets up everything you need for campaign IVR with DTMF.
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
from bot.models import Campaign, IVRMenu, IVRBridgeConfigModel
from sqlalchemy import select


async def setup_ivr():
    """Complete IVR setup for campaigns."""
    print("=" * 70)
    print("SIMPLE IVR SETUP FOR CAMPAIGNS")
    print("=" * 70)
    print()

    # Initialize
    encryption_key = os.getenv("ENCRYPTION_KEY")
    file_encryption_key = os.getenv("FILE_ENCRYPTION_KEY")
    if encryption_key and file_encryption_key:
        init_encryption(encryption_key, file_encryption_key)
    
    db_url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///bot.db")
    await init_db(db_url)

    async with get_session() as session:
        # Get campaign
        result = await session.execute(
            select(Campaign).where(Campaign.id == 1)
        )
        campaign = result.scalar_one_or_none()
        
        if not campaign:
            print("❌ Campaign not found!")
            return
        
        print(f"📋 Campaign: {campaign.name}")
        print(f"   Status: {campaign.status}")
        print(f"   Trunk: {campaign.trunk}")
        print(f"   Caller ID: {campaign.caller_id}")
        print()
        
        # Create IVR Bridge Config
        config_id = "campaign_1_ivr_config"
        
        result = await session.execute(
            select(IVRBridgeConfigModel).where(IVRBridgeConfigModel.config_id == config_id)
        )
        existing_config = result.scalar_one_or_none()
        
        if existing_config:
            print(f"✅ IVR Bridge Config already exists: {config_id}")
        else:
            print(f"Creating IVR Bridge Config: {config_id}")
            
            # Use the existing TTS audio
            audio_uri = campaign.ivr_prompt_file or "sound:custom/tts_85a58baf-93ab-4cec-a6c9-e67b3f9d723a_20260430_152408"
            
            config = IVRBridgeConfigModel(
                config_id=config_id,
                name="Campaign 1 IVR Config",
                audio_prompt_uri=audio_uri,
                bridge_digit="1",
                additional_mappings_json=None,
                timeout_seconds=15,
                max_retries=3,
                input_type="dtmf",
                whisper_template_id=None,
                created_by=int(os.getenv("SUPER_ADMIN_ID", 0))
            )
            session.add(config)
            await session.commit()
            print(f"✅ IVR Bridge Config created!")
        
        print()
        print("=" * 70)
        print("IVR CONFIGURATION")
        print("=" * 70)
        print()
        print("Audio Prompt:")
        print(f"  {campaign.ivr_prompt_file}")
        print()
        print("DTMF Mappings:")
        print("  • Press 1 → Bridge to agent")
        print("  • No response → Timeout after 15 seconds")
        print("  • Max retries → 3 times")
        print()
        print("=" * 70)
        print("HOW IT WORKS")
        print("=" * 70)
        print()
        print("1. Campaign dials a lead")
        print("2. Lead answers the phone")
        print("3. Lead hears the audio prompt")
        print("4. Lead presses 1 on their phone")
        print("5. Lead is connected to an available agent")
        print("6. Agent receives notification in Telegram")
        print("7. Agent can accept or reject the call")
        print()
        print("=" * 70)
        print("TESTING")
        print("=" * 70)
        print()
        print("To test the IVR:")
        print()
        print("1. Create a test CSV with YOUR phone number:")
        print("   phone_number,name")
        print("   +1YOUR_NUMBER,TestCall")
        print()
        print("2. Import the CSV to Campaign 1")
        print()
        print("3. Start the campaign from Telegram bot")
        print()
        print("4. Answer your phone when it rings")
        print()
        print("5. Listen to the prompt and press 1")
        print()
        print("6. You should be connected!")
        print()
        print("=" * 70)
        print("MONITORING")
        print("=" * 70)
        print()
        print("Watch logs in real-time:")
        print("  ssh -i ~/.ssh/vps_key root@192.109.200.149 \\")
        print("    'journalctl -u trial-ccaas -f'")
        print()
        print("Look for these messages:")
        print("  • 'Originated call to...' - Call placed")
        print("  • 'Starting IVR menu...' - IVR started")
        print("  • 'DTMF received: 1' - You pressed 1")
        print("  • 'transfer_to_agent' - Bridging to agent")
        print()


if __name__ == "__main__":
    asyncio.run(setup_ivr())
