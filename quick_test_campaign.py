#!/usr/bin/env python3
"""
Quick Campaign Test

Quickly add a test lead and start the campaign for testing.
"""

import asyncio
import os
import sys
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, ".")

from bot.database import init_db, get_session
from bot.encryption import init_encryption
from bot.models import Campaign, Lead
from bot.dialer.lead_manager import LeadManager
from sqlalchemy import select


async def quick_test():
    """Quick test setup."""
    print("=" * 70)
    print("QUICK CAMPAIGN TEST")
    print("=" * 70)
    print()

    # Initialize
    encryption_key = os.getenv("ENCRYPTION_KEY")
    file_encryption_key = os.getenv("FILE_ENCRYPTION_KEY")
    if encryption_key and file_encryption_key:
        init_encryption(encryption_key, file_encryption_key)
    
    db_url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///bot.db")
    await init_db(db_url)

    # Get test phone number
    test_number = input("Enter YOUR phone number to test (E.164 format, e.g., +12025551234): ").strip()
    
    if not test_number.startswith("+"):
        print("❌ Number must start with + (E.164 format)")
        return
    
    print()
    print(f"Test number: {test_number}")
    print()

    async with get_session() as session:
        # Get campaign
        result = await session.execute(
            select(Campaign).where(Campaign.id == 1)
        )
        campaign = result.scalar_one_or_none()
        
        if not campaign:
            print("❌ Campaign not found!")
            return
        
        print(f"Campaign: {campaign.name}")
        print()
        
        # Check if lead already exists
        result = await session.execute(
            select(Lead).where(
                Lead.campaign_id == 1,
                Lead.phone_number == test_number
            )
        )
        existing_lead = result.scalar_one_or_none()
        
        if existing_lead:
            print(f"⚠️  Lead already exists (ID: {existing_lead.id})")
            print(f"   Status: {existing_lead.status}")
            
            # Reset to pending if needed
            if existing_lead.status != "pending":
                print(f"   Resetting status to 'pending'...")
                existing_lead.status = "pending"
                existing_lead.disposition = None
                existing_lead.dialed_at = None
                existing_lead.completed_at = None
                await session.commit()
                print(f"   ✅ Lead reset to pending")
        else:
            print(f"Creating test lead...")
            lead = Lead(
                campaign_id=1,
                phone_number=test_number,
                name="Test Call",
                status="pending"
            )
            session.add(lead)
            await session.commit()
            print(f"✅ Test lead created!")
        
        print()
        print("=" * 70)
        print("READY TO TEST!")
        print("=" * 70)
        print()
        print("Now do the following:")
        print()
        print("1. Open your Telegram bot")
        print("2. Go to Campaign Management")
        print("3. Select 'Start Campaign'")
        print("4. Choose 'Campaign Test 1'")
        print()
        print("5. Your phone will ring shortly!")
        print("6. Answer the call")
        print("7. Listen to the prompt")
        print("8. Press 1 on your phone keypad")
        print()
        print("Expected behavior:")
        print("  • You hear the audio prompt")
        print("  • You press 1")
        print("  • You are connected to an agent (or hear hold music)")
        print()
        print("Monitor logs:")
        print("  ssh -i ~/.ssh/vps_key root@192.109.200.149 \\")
        print("    'journalctl -u trial-ccaas -f | grep -i \"campaign\\|dial\\|ivr\\|dtmf\"'")
        print()


if __name__ == "__main__":
    asyncio.run(quick_test())
