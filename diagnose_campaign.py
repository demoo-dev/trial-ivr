#!/usr/bin/env python3
"""
Campaign Diagnostic Script

Run this to check if your campaign is properly configured and why it might not be dialing.
"""

import asyncio
import sys
import os
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Add bot directory to path
sys.path.insert(0, ".")

from bot.database import init_db, get_session
from bot.models import Campaign, Lead
from bot.encryption import init_encryption


async def diagnose():
    """Run diagnostic checks on campaigns and leads."""
    print("=" * 60)
    print("CAMPAIGN DIAGNOSTIC TOOL")
    print("=" * 60)
    print()

    # Initialize encryption
    encryption_key = os.getenv("ENCRYPTION_KEY")
    file_encryption_key = os.getenv("FILE_ENCRYPTION_KEY")
    if encryption_key and file_encryption_key:
        init_encryption(encryption_key, file_encryption_key)
    
    # Initialize database
    db_url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///bot.db")
    await init_db(db_url)

    async with get_session() as session:
        # Check campaigns
        print("📋 CAMPAIGNS:")
        print("-" * 60)
        from sqlalchemy import select
        result = await session.execute(select(Campaign).order_by(Campaign.id))
        campaigns = result.scalars().all()

        if not campaigns:
            print("❌ No campaigns found!")
            return

        for campaign in campaigns:
            print(f"\nCampaign ID: {campaign.id}")
            print(f"  Name: {campaign.name}")
            print(f"  Status: {campaign.status}")
            print(f"  Trunk: {campaign.trunk}")
            print(f"  Caller ID: {campaign.caller_id}")
            print(f"  IVR Prompt: {campaign.ivr_prompt_file}")
            print(f"  Created By: {campaign.created_by}")

            # Check leads for this campaign
            lead_result = await session.execute(
                select(Lead).where(Lead.campaign_id == campaign.id)
            )
            leads = lead_result.scalars().all()

            print(f"\n  📞 LEADS ({len(leads)} total):")
            if not leads:
                print("    ❌ No leads found for this campaign!")
                print("    → This is why the campaign isn't dialing!")
            else:
                for lead in leads:
                    print(f"    • ID: {lead.id}")
                    print(f"      Phone: {lead.phone_number}")
                    print(f"      Name: {lead.name or 'N/A'}")
                    print(f"      Status: {lead.status}")
                    print(f"      Disposition: {lead.disposition or 'N/A'}")
                    if lead.dialed_at:
                        print(f"      Dialed At: {lead.dialed_at}")
                    print()

    print()
    print("=" * 60)
    print("DIAGNOSTIC CHECKS:")
    print("=" * 60)
    print()

    # Check 1: Campaign status
    running_campaigns = [c for c in campaigns if c.status == "running"]
    if not running_campaigns:
        print("❌ No campaigns are in 'running' status")
        print("   → Start a campaign from the bot menu")
    else:
        print(f"✅ {len(running_campaigns)} campaign(s) running")

    # Check 2: Pending leads
    async with get_session() as session:
        for campaign in running_campaigns:
            result = await session.execute(
                select(Lead)
                .where(Lead.campaign_id == campaign.id)
                .where(Lead.status == "pending")
            )
            pending = result.scalars().all()
            if not pending:
                print(f"❌ Campaign {campaign.id} has no pending leads")
                print("   → Import leads via CSV or add them manually")
            else:
                print(f"✅ Campaign {campaign.id} has {len(pending)} pending lead(s)")

    # Check 3: Configuration
    print()
    print("CONFIGURATION TO CHECK:")
    print("  1. Is Asterisk running?")
    print("  2. Is ARI enabled in Asterisk? (check http.conf, ari.conf)")
    print("  3. Can the bot connect to ARI? (check .env: ARI_URL, ARI_USERNAME, ARI_PASSWORD)")
    print("  4. Does the IVR prompt file exist? (check ivr_prompt_file path)")
    print("  5. Is the trunk configured in pjsip.conf?")
    print("  6. Is the bot running? (python -m bot)")
    print()


if __name__ == "__main__":
    asyncio.run(diagnose())
