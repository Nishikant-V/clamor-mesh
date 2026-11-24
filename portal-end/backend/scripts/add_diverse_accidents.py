#!/usr/bin/env python3
"""
Add diverse emergency accidents across all priority levels (P1, P2, P3, P4)
and sync them to seed_data.json and Render backend.
"""
import random
import sys
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from database import SessionLocal
from models.report import Report
from models.user import User
from models.node import Node
import urllib.request
import urllib.error

NEW_ACCIDENTS = [
    # --- P1: CRITICAL (Life-threatening, mass casualties, structural disasters) ---
    {
        "priority": 1,
        "ai_priority": 1,
        "category": 3,  # FIRE
        "people": 16,
        "needs": 7,     # Medical + Evac + Shelter
        "location": "Port Refinery Fuel Storage Tank 4",
        "message": "Massive hydrocarbon tank fire following lightning strike. Thermal radiation threatening Tank 5. 16 workers unaccounted for, black smoke engulfing access road.",
        "ai_summary": "P1 CRITICAL: Major petrochemical fuel tank fire with severe explosion risk. Immediate multi-agency suppression, foaming units, and mass casualty evacuation required.",
        "ai_responders": ["fire_rescue", "hazmat_specialist", "medical_ems", "law_enforcement"],
        "gps_lat": 33.7785,
        "gps_lon": -84.3995,
        "gps_accuracy": 5,
        "status": "received",
    },
    {
        "priority": 1,
        "ai_priority": 1,
        "category": 2,  # TRAPPED
        "people": 34,
        "needs": 5,
        "location": "Regional Commuter Rail Junction 12",
        "message": "Head-on collision between commuter train and freight cars. 2 passenger cars telescoped, heavy smoke in cars, dozens trapped under mangled steel.",
        "ai_summary": "P1 CRITICAL: Train collision with mass entrapment in passenger cars. Heavy hydraulic extrication, triage units, and search-and-rescue teams needed urgently.",
        "ai_responders": ["technical_sar", "fire_rescue", "medical_ems"],
        "gps_lat": 33.7682,
        "gps_lon": -84.3884,
        "gps_accuracy": 8,
        "status": "received",
    },
    {
        "priority": 1,
        "ai_priority": 1,
        "category": 7,  # HAZMAT
        "people": 22,
        "needs": 3,
        "location": "Bio-Chemical Research Labs Complex B",
        "message": "Cylinder manifold burst leaking toxic chlorine gas into central ventilation. 22 technicians incapacitated on 3rd floor, gas plume venting toward nearby residential blocks.",
        "ai_summary": "P1 CRITICAL: Toxic chlorine gas leak venting into residential sector. Level-A hazmat intervention, downwind evacuation, and respiratory decontamination required.",
        "ai_responders": ["hazmat_specialist", "fire_rescue", "medical_ems", "law_enforcement"],
        "gps_lat": 33.7749,
        "gps_lon": -84.3962,
        "gps_accuracy": 6,
        "status": "received",
    },
    {
        "priority": 1,
        "ai_priority": 1,
        "category": 5,  # STRUCTURAL
        "people": 12,
        "needs": 7,
        "location": "Downtown Multi-Level Parking Garage B2",
        "message": "Structural collapse of 2 underground levels following foundation shear failure. 9 vehicles crushed under concrete slabs, live natural gas main ruptured.",
        "ai_summary": "P1 CRITICAL: Multi-level structural pancaking with gas leak. Acoustic listening devices, canine SAR teams, and gas utility isolation required.",
        "ai_responders": ["technical_sar", "fire_rescue", "medical_ems"],
        "gps_lat": 33.7712,
        "gps_lon": -84.3929,
        "gps_accuracy": 7,
        "status": "received",
    },
    {
        "priority": 1,
        "ai_priority": 1,
        "category": 1,  # MEDICAL
        "people": 19,
        "needs": 1,
        "location": "Steel Rolling Foundry Blast Furnace 3",
        "message": "Molten slag explosion sprayed molten metal across floor. 19 workers with extensive full-thickness burns and severe airway inhalation trauma. Triage required.",
        "ai_summary": "P1 CRITICAL: Mass casualty burn disaster at steel foundry. Air medical transport, regional burn center trauma activation, and urgent fluid resuscitation units needed.",
        "ai_responders": ["medical_ems", "fire_rescue"],
        "gps_lat": 33.7658,
        "gps_lon": -84.4011,
        "gps_accuracy": 5,
        "status": "received",
    },
    {
        "priority": 1,
        "ai_priority": 1,
        "category": 4,  # FLOOD
        "people": 14,
        "needs": 7,
        "location": "Riverside Mobile Home Community Sector 1",
        "message": "Levee wall collapsed under torrential runoff. 4-meter flood wave swept 8 homes off foundations. 14 residents trapped on rooftops, current rising rapidly.",
        "ai_summary": "P1 CRITICAL: Levee breach and rapid inundation of residential park. Swiftwater rescue boats, helicopter hoisting, and emergency flotation deployment needed.",
        "ai_responders": ["coast_guard", "technical_sar", "medical_ems"],
        "gps_lat": 33.7761,
        "gps_lon": -84.3862,
        "gps_accuracy": 9,
        "status": "received",
    },
    {
        "priority": 1,
        "ai_priority": 1,
        "category": 2,  # TRAPPED
        "people": 28,
        "needs": 5,
        "location": "Westfield Shopping Mall Escalator Atrium",
        "message": "Glass atrium dome collapsed onto packed central food court. Heavy steel framing pinning multiple shoppers, severe bleeding, secondary fire in kiosk.",
        "ai_summary": "P1 CRITICAL: Glass atrium structural failure over public food court. Heavy rigging, mass trauma response, and emergency triage station setup required.",
        "ai_responders": ["technical_sar", "fire_rescue", "medical_ems"],
        "gps_lat": 33.7735,
        "gps_lon": -84.3980,
        "gps_accuracy": 4,
        "status": "received",
    },

    # --- P2: HIGH (Severe damage, high potential for escalation, isolated trauma) ---
    {
        "priority": 2,
        "ai_priority": 2,
        "category": 2,  # TRAPPED
        "people": 8,
        "needs": 5,
        "location": "Skyline Corporate Tower Car 7 (Floor 24)",
        "message": "Express elevator counterweight seized in shaft. Elevator cab suspended by safety governor between floors 23 and 24. 8 occupants trapped, power failure in cab.",
        "ai_summary": "P2 HIGH: High-rise elevator car entrapment with power outage. High-angle technical rescue team required for shaft descent and occupant transfer.",
        "ai_responders": ["technical_sar", "fire_rescue"],
        "gps_lat": 33.7720,
        "gps_lon": -84.3905,
        "gps_accuracy": 6,
        "status": "received",
    },
    {
        "priority": 2,
        "ai_priority": 2,
        "category": 1,  # MEDICAL
        "people": 15,
        "needs": 1,
        "location": "Interstate 85 South Exit Ramp 42",
        "message": "Charter tour bus skidded on diesel slick and rolled onto side barrier. 15 passengers injured with head concussions, limb fractures, and lacerations.",
        "ai_summary": "P2 HIGH: Rollover bus collision on interstate exit. Multiple BLS and ALS ambulances requested, highway lane closure for safe responder ingress.",
        "ai_responders": ["medical_ems", "law_enforcement", "fire_rescue"],
        "gps_lat": 33.7675,
        "gps_lon": -84.3950,
        "gps_accuracy": 8,
        "status": "received",
    },
    {
        "priority": 2,
        "ai_priority": 2,
        "category": 7,  # HAZMAT
        "people": 4,
        "needs": 3,
        "location": "Highway Freight Terminal Dock 9",
        "message": "Forklift punctured intermediate bulk container of 98% sulfuric acid. 300 gallons pooling on loading ramp, acid reacting with organic pallets generating fumes.",
        "ai_summary": "P2 HIGH: Sulfuric acid spill on warehouse loading dock. Hazmat containment berms, soda ash neutralizer, and eye wash decontamination required.",
        "ai_responders": ["hazmat_specialist", "fire_rescue"],
        "gps_lat": 33.7798,
        "gps_lon": -84.4035,
        "gps_accuracy": 7,
        "status": "received",
    },
    {
        "priority": 2,
        "ai_priority": 2,
        "category": 3,  # FIRE
        "people": 6,
        "needs": 3,
        "location": "Oakridge Lumber & Milling Yard",
        "message": "Dry sawdust silo ignited by static discharge. 3-alarm fire spreading to adjacent timber stockpiles and dry kiln units. Strong wind spreading embers toward school.",
        "ai_summary": "P2 HIGH: Fast-spreading industrial timber mill fire. High-volume master streams, ember patrols, and precautionary evacuation of downwind school.",
        "ai_responders": ["fire_rescue", "law_enforcement"],
        "gps_lat": 33.7825,
        "gps_lon": -84.3930,
        "gps_accuracy": 6,
        "status": "received",
    },
    {
        "priority": 2,
        "ai_priority": 2,
        "category": 4,  # FLOOD
        "people": 5,
        "needs": 5,
        "location": "Peachtree Creek Underpass Crossing",
        "message": "Underpass submerged under 7 feet of storm runoff. Delivery van and sedan stalled; 5 occupants climbed onto roofs as water reaches windshields.",
        "ai_summary": "P2 HIGH: Vehicles submerged in underpass flash flood. Swiftwater rescue unit and motorized Zodiac craft needed to extract trapped drivers.",
        "ai_responders": ["technical_sar", "fire_rescue", "medical_ems"],
        "gps_lat": 33.7705,
        "gps_lon": -84.3870,
        "gps_accuracy": 5,
        "status": "received",
    },
    {
        "priority": 2,
        "ai_priority": 2,
        "category": 6,  # SECURITY
        "people": 10,
        "needs": 2,
        "location": "Substation Central Power Switching Yard",
        "message": "Armed trespassers breached security fence and threw thermite incendiaries onto high-voltage transformer banks. Active fires on two 230kV switchgears.",
        "ai_summary": "P2 HIGH: Sabotage attack on electrical substation. Law enforcement tactical containment and utility grid fire suppression response required.",
        "ai_responders": ["law_enforcement", "fire_rescue"],
        "gps_lat": 33.7840,
        "gps_lon": -84.3975,
        "gps_accuracy": 5,
        "status": "received",
    },
    {
        "priority": 2,
        "ai_priority": 2,
        "category": 5,  # STRUCTURAL
        "people": 7,
        "needs": 5,
        "location": "Historic Grand Theater Stage Proscenium",
        "message": "Main proscenium arch masonry cracked and sagged 18 inches during earthquake tremor. 7 stage crew evacuated but ceiling plaster falling into orchestra pit.",
        "ai_summary": "P2 HIGH: Structural failure of historic theater masonry arch. Structural engineers and shoring teams needed to stabilize load-bearing walls.",
        "ai_responders": ["technical_sar", "fire_rescue"],
        "gps_lat": 33.7752,
        "gps_lon": -84.3910,
        "gps_accuracy": 6,
        "status": "received",
    },

    # --- P3: MEDIUM (Moderate risk, infrastructure disruption, non-critical injuries) ---
    {
        "priority": 3,
        "ai_priority": 3,
        "category": 4,  # FLOOD
        "people": 9,
        "needs": 4,
        "location": "Fisherman Wharf Fish Cold Storage Complex",
        "message": "High king-tide combined with storm surge breached sea dock wall. 2 feet of water in processing warehouse; ammonia refrigeration coolant line threatened.",
        "ai_summary": "P3 MEDIUM: Tidal flooding of commercial cold storage facility. High-capacity dewatering trash pumps and electrical isolation required.",
        "ai_responders": ["coast_guard", "technical_sar"],
        "gps_lat": 33.7770,
        "gps_lon": -84.3855,
        "gps_accuracy": 10,
        "status": "received",
    },
    {
        "priority": 3,
        "ai_priority": 3,
        "category": 8,  # OTHER
        "people": 2,
        "needs": 4,
        "location": "Apex Communications Cellular Node Tower 14",
        "message": "Primary generator ran dry; battery backup at 15%. Regional cellular coverage for 15,000 residents will drop in 45 minutes unless emergency diesel supplied.",
        "ai_summary": "P3 MEDIUM: Imminent emergency communications tower blackout. Urgent diesel fuel resupply tanker and electrical technician dispatch required.",
        "ai_responders": ["technical_sar", "telecom_support"],
        "gps_lat": 33.7810,
        "gps_lon": -84.4020,
        "gps_accuracy": 12,
        "status": "received",
    },
    {
        "priority": 3,
        "ai_priority": 3,
        "category": 1,  # MEDICAL
        "people": 11,
        "needs": 1,
        "location": "City Athletic Stadium South Concourse",
        "message": "Heat stress and dehydration wave during youth athletic finals. 11 participants suffering muscle cramping, dizziness, and mild heat exhaustion. First aid requested.",
        "ai_summary": "P3 MEDIUM: Cluster of heat exhaustion cases at athletic event. Mobile cooling tent, electrolyte rehydration supplies, and paramedic assessment needed.",
        "ai_responders": ["medical_ems", "humanitarian_care"],
        "gps_lat": 33.7690,
        "gps_lon": -84.3940,
        "gps_accuracy": 8,
        "status": "received",
    },
    {
        "priority": 3,
        "ai_priority": 3,
        "category": 6,  # SECURITY
        "people": 0,
        "needs": 2,
        "location": "Civic Center Plaza East Gate Barrier",
        "message": "Protest crowd pushed down security barriers and broke glass doors of civic records office. No staff injured; police presence requested to secure perimeter.",
        "ai_summary": "P3 MEDIUM: Public civil disturbance and perimeter damage at municipal building. Crowd management squad and temporary security fencing required.",
        "ai_responders": ["law_enforcement"],
        "gps_lat": 33.7740,
        "gps_lon": -84.3900,
        "gps_accuracy": 7,
        "status": "received",
    },
    {
        "priority": 3,
        "ai_priority": 3,
        "category": 3,  # FIRE
        "people": 0,
        "needs": 3,
        "location": "Industrial Spur Railway Embankment",
        "message": "Grass and brush fire ignited along 400 meters of railway bank by train brake sparks. Fire creeping toward pallet storage yard.",
        "ai_summary": "P3 MEDIUM: Railway embankment wildland-urban interface fire. Brush trucks and fire line trenching requested before freight yard is compromised.",
        "ai_responders": ["fire_rescue"],
        "gps_lat": 33.7665,
        "gps_lon": -84.3990,
        "gps_accuracy": 9,
        "status": "received",
    },
    {
        "priority": 3,
        "ai_priority": 3,
        "category": 5,  # STRUCTURAL
        "people": 3,
        "needs": 5,
        "location": "Spring Street Pedestrian Skybridge",
        "message": "Oversized cement mixer clipped underside of pedestrian overpass. Concrete spalling on bridge underside; walkway closed to prevent pedestrian falls.",
        "ai_summary": "P3 MEDIUM: Bridge vehicle strike and underside concrete fracture. Structural inspection crew and traffic diversion required.",
        "ai_responders": ["technical_sar", "law_enforcement"],
        "gps_lat": 33.7730,
        "gps_lon": -84.3890,
        "gps_accuracy": 6,
        "status": "received",
    },

    # --- P4: LOW (Minor, routine, non-emergency, informational) ---
    {
        "priority": 4,
        "ai_priority": 4,
        "category": 8,  # OTHER
        "people": 0,
        "needs": 0,
        "location": "Northside Commercial Alley behind 4th Ave",
        "message": "Storm blew construction drywall and plastic wrap across service alley. Trash bins overturned, blocking delivery truck access.",
        "ai_summary": "P4 LOW: Non-hazardous construction debris blocking service alley. Municipal sanitation and street sweepers requested.",
        "ai_responders": ["public_works"],
        "gps_lat": 33.7765,
        "gps_lon": -84.3945,
        "gps_accuracy": 15,
        "status": "received",
    },
    {
        "priority": 4,
        "ai_priority": 4,
        "category": 4,  # FLOOD
        "people": 0,
        "needs": 0,
        "location": "Maplewood Residential Cul-de-sac",
        "message": "Stormwater catch basin clogged by autumn leaves. 4 inches of standing puddle on street curb; driveways accessible, no water inside homes.",
        "ai_summary": "P4 LOW: Street gutter drain clogged by leaves with minor puddle. Public works storm drain clearing requested.",
        "ai_responders": ["public_works"],
        "gps_lat": 33.7815,
        "gps_lon": -84.3880,
        "gps_accuracy": 14,
        "status": "received",
    },
    {
        "priority": 4,
        "ai_priority": 4,
        "category": 8,  # OTHER
        "people": 0,
        "needs": 0,
        "location": "Highland Ave & 10th St Intersection",
        "message": "Traffic signal controller box flashing yellow in all four directions following brief brownout. Traffic moving slowly without gridlock.",
        "ai_summary": "P4 LOW: Traffic signal flashing yellow. Traffic engineering technician requested to reset signal timings.",
        "ai_responders": ["public_works", "law_enforcement"],
        "gps_lat": 33.7780,
        "gps_lon": -84.3915,
        "gps_accuracy": 8,
        "status": "received",
    },
    {
        "priority": 4,
        "ai_priority": 4,
        "category": 8,  # OTHER
        "people": 0,
        "needs": 0,
        "location": "Central Green Park Promenade",
        "message": "Large decayed oak tree branch cracked and hanging 8 feet above pedestrian jogging path. No injuries, area taped off with caution tape.",
        "ai_summary": "P4 LOW: Damaged tree limb hanging over park trail. Parks arborists requested for chainsaw branch removal.",
        "ai_responders": ["public_works"],
        "gps_lat": 33.7710,
        "gps_lon": -84.3970,
        "gps_accuracy": 10,
        "status": "received",
    },
    {
        "priority": 4,
        "ai_priority": 4,
        "category": 8,  # OTHER
        "people": 0,
        "needs": 0,
        "location": "Southwest Transit Kiosk Bus Stop",
        "message": "Solar battery bank at community USB charging station tripped offline. Commuters unable to recharge phones.",
        "ai_summary": "P4 LOW: Community solar charging kiosk breaker tripped. Municipal maintenance check requested.",
        "ai_responders": ["public_works"],
        "gps_lat": 33.7660,
        "gps_lon": -84.3920,
        "gps_accuracy": 12,
        "status": "received",
    },
]

def main():
    db = SessionLocal()
    users = db.query(User).all()
    user_ids = [u.user_id for u in users]
    if not user_ids:
        print("No users found! Creating default users...")
        for uid in [1001, 1002, 1003]:
            db.add(User(user_id=uid, name=f"User {uid}", phone="555-0100"))
        db.commit()
        user_ids = [1001, 1002, 1003]

    nodes = [n.node_id for n in db.query(Node).all()] or [10, 11]

    # Find maximum msg_id currently in database
    existing_reports = db.query(Report).all()
    existing_msg_ids = {r.msg_id for r in existing_reports}
    base_msg_id = 910000

    now = datetime.now(timezone.utc)
    added = 0

    for i, acc in enumerate(NEW_ACCIDENTS):
        msg_id = base_msg_id + i + 1
        while msg_id in existing_msg_ids:
            msg_id += 100
        existing_msg_ids.add(msg_id)

        # Stagger created_at times across recent hours
        time_offset = timedelta(minutes=random.randint(5, 360))
        rep_time = now - time_offset

        origin_node = random.choice(nodes)
        path = [origin_node, 9]

        rep = Report(
            msg_id=msg_id,
            attempt=0,
            user_id=random.choice(user_ids),
            origin=origin_node,
            path=path,
            category=acc["category"],
            people=acc["people"],
            needs=acc["needs"],
            gps_lat=acc["gps_lat"],
            gps_lon=acc["gps_lon"],
            gps_accuracy=acc["gps_accuracy"],
            location=acc["location"],
            message=acc["message"],
            created_at=rep_time,
            acked_at=rep_time + timedelta(seconds=random.randint(2, 30)),
            status=acc["status"],
            resolved=False,
            priority=acc["priority"],
            ai_priority=acc["ai_priority"],
            ai_category=acc["category"],
            ai_summary=acc["ai_summary"],
            ai_responders=acc["ai_responders"],
        )
        db.add(rep)
        added += 1

    db.commit()
    print(f"Successfully added {added} new diverse emergency incidents to local portal.db!")

    # Check new totals
    all_unresolved = db.query(Report).filter(Report.resolved == False).all()
    from collections import Counter
    counts = Counter(r.priority for r in all_unresolved)
    print(f"Total active unresolved incidents: {len(all_unresolved)}")
    print(f"Distribution: P1 (Critical): {counts.get(1, 0)}, P2 (High): {counts.get(2, 0)}, P3 (Medium): {counts.get(3, 0)}, P4 (Low): {counts.get(4, 0)}")

    # Export to seed_data.json
    print("\nExporting local database to seed_data.json...")
    users = db.query(User).all()
    reports = db.query(Report).all()
    nodes = db.query(Node).all()
    from models.message import Message
    messages = db.query(Message).all()

    def ser_user(u):
        return {
            "user_id": u.user_id,
            "name": u.name,
            "phone": u.phone,
            "first_seen": u.first_seen.isoformat() if u.first_seen else None,
            "last_seen": u.last_seen.isoformat() if u.last_seen else None,
        }

    def ser_report(r):
        return {
            "id": r.id,
            "msg_id": r.msg_id,
            "attempt": r.attempt,
            "user_id": r.user_id,
            "origin": r.origin,
            "path": r.path,
            "category": r.category,
            "people": r.people,
            "needs": r.needs,
            "gps_lat": r.gps_lat,
            "gps_lon": r.gps_lon,
            "gps_accuracy": r.gps_accuracy,
            "location": r.location,
            "message": r.message,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "acked_at": r.acked_at.isoformat() if r.acked_at else None,
            "status": r.status,
            "resolved": bool(r.resolved),
            "priority": r.priority,
            "ai_priority": r.ai_priority,
            "ai_category": r.ai_category,
            "ai_summary": r.ai_summary,
            "ai_responders": r.ai_responders,
        }

    def ser_node(n):
        return {
            "node_id": n.node_id,
            "role": n.role,
            "status": n.status,
            "clients": n.clients,
            "path": n.path,
            "uptime_s": n.uptime_s,
            "tx": n.tx,
            "rx": n.rx,
            "battery": n.battery,
            "neighbors": n.neighbors,
            "last_seen": n.last_seen.isoformat() if n.last_seen else None,
        }

    def ser_msg(m):
        return {
            "id": m.id,
            "msg_id": m.msg_id,
            "direction": m.direction,
            "user_id": m.user_id,
            "reply_to": m.reply_to,
            "target_node": m.target_node,
            "path": m.path,
            "sender": m.sender,
            "text": m.text,
            "status": m.status,
            "created_at": m.created_at.isoformat() if m.created_at else None,
        }

    export_payload = {
        "users": [ser_user(u) for u in users],
        "reports": [ser_report(r) for r in reports],
        "nodes": [ser_node(n) for n in nodes],
        "messages": [ser_msg(m) for m in messages],
    }

    seed_path = BACKEND_DIR / "data" / "seed_data.json"
    seed_path.write_text(json.dumps(export_payload, indent=2))
    print(f"Saved {seed_path} with {len(export_payload['reports'])} reports.")

    db.close()

    # Now attempt to sync to Render backend
    render_url = "https://clamor-mesh.onrender.com/api/debug/import"
    print(f"\nSyncing to Render backend: {render_url} ...")
    try:
        req_data = json.dumps({"mode": "replace", **export_payload}).encode("utf-8")
        req = urllib.request.Request(
            render_url,
            data=req_data,
            headers={"Content-Type": "application/json", "User-Agent": "Net0-Sync/1.0"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8")
            print(f"Render Sync SUCCESS! HTTP {resp.status}: {body[:200]}")
    except Exception as e:
        print(f"Note: Render sync network request: {e}")

if __name__ == "__main__":
    main()
