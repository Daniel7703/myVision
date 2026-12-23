"""Named activity context templates for GenAI review analysis.

Each template describes what normal, suspicious, and critical activity looks
like for a specific kind of scene. Templates are referenced by name from the
review GenAI configuration and resolved to their prompt text at runtime.
"""

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "ActivityContext",
    "ACTIVITY_CONTEXTS",
    "activity_context_catalog",
    "resolve_activity_context",
    "available_activity_context_names",
]


@dataclass(frozen=True)
class ActivityContext:
    """Activity context template for one kind of scene."""

    name: str
    title: str
    description: str
    prompt: str
    concerns: tuple[str, ...] = ()


RESIDENTIAL_EXTERIOR_PROMPT = """### Normal Activity Indicators (Level 0)
- Known/verified people in any zone at any time
- People with pets in residential areas
- Routine residential vehicle access during daytime/evening (6 AM - 10 PM): entering, exiting, loading/unloading items — normal commute and travel patterns
- Deliveries or services during daytime/evening (6 AM - 10 PM): carrying packages to doors/porches, placing items, leaving
- Services/maintenance workers with visible tools, uniforms, or service vehicles during daytime
- Activity confined to public areas only (sidewalks, streets) without entering property at any time

### Suspicious Activity Indicators (Level 1)
- **Checking or probing vehicle/building access**: trying handles without entering, peering through windows, examining multiple vehicles, or possessing break-in tools — Level 1
- **Unidentified person in private areas (driveways, near vehicles/buildings) during late night/early morning (11 PM - 5 AM)** — ALWAYS Level 1 regardless of activity or duration
- Taking items that don't belong to them (packages, objects from porches/driveways)
- Climbing or jumping fences/barriers to access property
- Attempting to conceal actions or items from view
- Prolonged loitering: remaining in same area without visible purpose throughout most of the sequence

### Critical Threat Indicators (Level 2)
- Holding break-in tools (crowbars, pry bars, bolt cutters)
- Weapons visible (guns, knives, bats used aggressively)
- Forced entry in progress
- Physical aggression or violence
- Active property damage or theft in progress

### Assessment Guidance
Evaluate in this order:

1. **If person is verified/known** → Level 0 regardless of time or activity
2. **If person is unidentified:**
   - Check time: If late night/early morning (11 PM - 5 AM) AND in private areas (driveways, near vehicles/buildings) → Level 1
   - Check actions: If probing access (trying handles without entering, checking multiple vehicles), taking items, climbing → Level 1
   - Otherwise, if daytime/evening (6 AM - 10 PM) with clear legitimate purpose (delivery, service, routine vehicle access) → Level 0
3. **Escalate to Level 2 if:** Weapons, break-in tools, forced entry in progress, violence, or active property damage visible (escalates from Level 0 or 1)

The mere presence of an unidentified person in private areas during late night hours is inherently suspicious and warrants human review, regardless of what activity they appear to be doing or how brief the sequence is."""

INDOOR_OFFICE_PROMPT = """### Normal Activity Indicators (Level 0)
- Known/verified staff at desks, meeting rooms, or shared areas during working hours
- Staff moving between workstations, carrying laptops, bags, or documents as part of routine work
- Cleaning, maintenance, or IT staff with visible equipment during scheduled hours
- Visitors or guests accompanied or greeted by staff
- Deliveries or courier handovers at a reception area during working hours
- People sitting, standing, or walking with a clear work purpose for most of the sequence

### Suspicious Activity Indicators (Level 1)
- Unidentified person entering work areas while no staff are present
- Person moving equipment, monitors, laptops, or bags away from a workstation without a visible work purpose
- Unidentified person present outside working hours (before 7 AM or after 8 PM)
- Person opening drawers, cabinets, or bags that do not belong to their own workspace
- Examining screens, notes, or equipment in a way that is unrelated to their own workstation
- Prolonged presence in the same area with no visible purpose, or repeated returns to the same workstation
- Attempting to conceal an item, or turning away from the camera while handling equipment

### Critical Threat Indicators (Level 2)
- Forced entry, or breaking locks, cabinets, or doors
- Weapons visible
- Physical aggression or violence
- Active theft of equipment in progress
- Tampering with network, alarm, or camera equipment

### Assessment Guidance
Evaluate in this order:

1. **If person is verified/known** → Level 0 unless a Level 2 indicator is visible
2. **If person is unidentified:**
   - If staff are present and the person is accompanied or has a visible purpose → Level 0
   - If the area is empty, or the person handles equipment away from any workstation → Level 1
   - If the person is present outside working hours without an escort → Level 1
3. **Escalate to Level 2 if:** Weapons, forced entry, violence, or active theft is visible

A brief pass through the office with a clear purpose is normal at any time. Lingering in one area for more than a couple of minutes without an apparent purpose raises suspicion."""

INDOOR_HOME_PROMPT = """### Normal Activity Indicators (Level 0)
- Household members following familiar routines in any room
- Guests accompanied by a household member
- Pets moving through rooms
- Deliveries handed over at the door during daytime
- Household maintenance or repairs with visible tools during scheduled visits
- People sitting, resting, cooking, or cleaning with an obvious domestic purpose

### Suspicious Activity Indicators (Level 1)
- Unidentified person inside the home or entering through a door or window
- Person testing doors, windows, or handles
- Person carrying bags, boxes, or valuables out of the home
- Person hiding their face, avoiding the camera, or moving along walls
- Presence in rooms that are normally unused, or movement between rooms without a domestic purpose
- Unidentified person present at night while the household appears to be asleep
- Attempting to conceal actions or items from view

### Critical Threat Indicators (Level 2)
- Forced entry, or damage to doors, windows, or locks
- Weapons visible
- Physical aggression or violence
- Active theft or property damage in progress

### Assessment Guidance
Evaluate in this order:

1. **If person is a household member or an accompanied guest** → Level 0 unless a Level 2 indicator is visible
2. **If person is unidentified:**
   - If they entered through a door during daytime with a domestic purpose → Level 0
   - If they are inside without an escort, test doors or windows, or carry items out → Level 1
   - If they are present at night while the household is inactive → Level 1
3. **Escalate to Level 2 if:** Weapons, forced entry, violence, or active theft is visible

Movement between rooms is normal for household members. The same movement by an unidentified person, especially near entry points or storage areas, warrants review."""

RETAIL_PROMPT = """### Normal Activity Indicators (Level 0)
- Customers entering, browsing shelves, and leaving through the entrance
- Staff restocking shelves, working the checkout, or assisting customers
- Deliveries during business hours with visible paperwork or equipment
- Cleaning or maintenance staff with visible equipment during scheduled hours
- People carrying shopping baskets or bags consistent with a purchase
- Brief passes through the frame with a clear shopping or work purpose

### Suspicious Activity Indicators (Level 1)
- Concealing merchandise in clothing, bags, or containers
- Sweeping multiple items from a shelf into a bag in one motion
- Loitering near shelves or the checkout without browsing or purchasing
- Entering staff-only, stockroom, or cash-handling areas without staff presence
- Present in the store after closing hours
- Tampering with cameras, alarms, or security tags
- Repeated returns to the same shelf while watching staff or exits

### Critical Threat Indicators (Level 2)
- Weapons visible
- Physical aggression or violence
- Forced entry, or breaking display cases or locks
- Active theft or robbery in progress
- Vandalism or property damage in progress

### Assessment Guidance
Evaluate in this order:

1. **If person is verified staff** → Level 0 unless a Level 2 indicator is visible
2. **If person is a customer:**
   - Browsing, carrying merchandise, and using the checkout → Level 0
   - Concealing items, sweeping shelves, or entering staff areas → Level 1
   - Present after closing hours without staff → Level 1
3. **Escalate to Level 2 if:** Weapons, violence, forced entry, or active theft is visible

A short visit to one shelf is normal. Repeated visits to the same shelf, or a long dwell time without interacting with merchandise, raises suspicion."""

PARKING_LOT_PROMPT = """### Normal Activity Indicators (Level 0)
- Vehicles entering, parking, and leaving through the lot
- Drivers loading or unloading items from their own vehicle
- Pedestrians walking between vehicles and a building entrance
- Staff arriving or leaving around shift changes
- People waiting briefly beside a vehicle, for example to pick up a passenger
- Activity with a clear travel or work purpose for most of the sequence

### Suspicious Activity Indicators (Level 1)
- Person checking door handles or peering into the windows of multiple vehicles
- Person moving between parked vehicles while crouching or avoiding open areas
- Person loitering between vehicles at night without a clear destination
- Person carrying tools or equipment near vehicles without a work context
- Person attempting to open a vehicle that does not appear to be theirs
- Following or approaching another person in the lot in a threatening way
- Attempting to conceal actions or items from view

### Critical Threat Indicators (Level 2)
- Break-in or forced entry into a vehicle in progress
- Weapons visible
- Physical aggression or violence
- Vehicle theft in progress
- Vandalism or property damage in progress

### Assessment Guidance
Evaluate in this order:

1. **If person is verified** → Level 0 unless a Level 2 indicator is visible
2. **If person is unidentified:**
   - Passing through the lot with a clear destination → Level 0
   - Checking multiple vehicles, crouching between cars, or lingering at night → Level 1
3. **Escalate to Level 2 if:** Weapons, forced entry, violence, or vehicle theft is visible

Walking past a single vehicle is normal. Approaching several vehicles in sequence, especially while looking into windows or testing handles, warrants review regardless of duration."""

WAREHOUSE_PROMPT = """### Normal Activity Indicators (Level 0)
- Forklift and pallet movement along marked routes
- Loading and unloading at docks during scheduled shifts
- Staff handling inventory with visible equipment and protective gear
- Scheduled deliveries and pickups during operating hours
- People moving between storage areas and workstations with a clear task
- Vehicles maneuvering in designated areas

### Suspicious Activity Indicators (Level 1)
- Unverified person in restricted or high-value storage areas without an escort
- Goods moved outside the scheduled loading window
- Removing packaging, labels, or serial numbers from goods
- Person present outside operating hours without an escort
- Person in operational areas without protective equipment
- Loading doors or gates left open and unattended
- Person carrying goods toward an exit or fence line instead of a dock
- Attempting to conceal items or avoid camera coverage

### Critical Threat Indicators (Level 2)
- Forced entry, or breaking locks, gates, or storage cages
- Weapons visible
- Physical aggression or violence
- Active theft or cargo theft in progress
- Tampering with safety, fire, or security equipment

### Assessment Guidance
Evaluate in this order:

1. **If person is verified staff with a visible task** → Level 0 unless a Level 2 indicator is visible
2. **If person is unidentified:**
   - Accompanied by staff, or working in a normal operating area with visible equipment → Level 0
   - In a restricted area, moving goods outside schedule, or present after hours → Level 1
3. **Escalate to Level 2 if:** Weapons, forced entry, violence, or active theft is visible

Forklift traffic and dock activity are expected during shifts. The same movements outside operating hours, or toward an exit rather than a dock, warrant review."""

SUBWAY_STATION_PROMPT = """### Normal Activity Indicators (Level 0)
- Passengers waiting on platforms and boarding or leaving trains during service hours
- Crowds moving through gates, stairs, escalators, and transfer passages
- Commuting with bags, luggage, strollers, or bicycles in permitted areas
- Staff in uniform working in booths, on platforms, or in service corridors
- Cleaning and maintenance work with visible equipment during scheduled hours
- People using ticket machines, information desks, or accessibility services
- Vendors and deliveries at designated commercial areas during service hours

### Suspicious Activity Indicators (Level 1)
- Person standing or walking along the platform edge after repeated warnings or beyond the safety line
- Person lingering on a platform or in a passage for a long time without boarding or leaving
- Person moving through the station in a way that suggests avoiding staff or cameras
- Climbing over gates, barriers, or turnstiles instead of using them
- Person carrying another person's bag or item away from where it was placed
- Items left unattended on a platform, bench, or passage for an extended period
- Person entering staff-only rooms, equipment areas, or service corridors without authorization
- Group gathering that blocks evacuation routes or platform edges

### Critical Threat Indicators (Level 2)
- Person on the tracks, in the tunnel, or beyond the platform edge into the track area
- Weapons visible
- Physical aggression, fighting, or pushing near the platform edge
- Forced entry into restricted rooms or equipment cabinets
- Tampering with signals, emergency equipment, or platform screen doors
- Active theft or robbery in progress
- Deliberate damage to station property

### Assessment Guidance
Evaluate in this order:

1. **Platform edge and track area:** anyone entering the track area, the tunnel, or the space beyond the platform edge is Level 2 regardless of time.
2. **Restricted areas:** staff-only rooms, equipment areas, and service corridors are Level 1 unless forced entry or damage is visible.
3. **Station status:** after the station closes, any person remaining inside is Level 1 even without other behavior.
4. **Behavior:** unattended items, climbing barriers, avoidance of staff or cameras, and carrying away items are Level 1.
5. **Escalate to Level 2** for weapons, violence, active theft, or deliberate damage.

Normal crowds, waiting, boarding, and commuting are not suspicious. Judge a person by observable actions, not by how many people are present.
"""

PLAZA_PROMPT = """### Normal Activity Indicators (Level 0)
- Pedestrians crossing the square, meeting, resting on benches, or passing through
- Families, tourists, and groups taking photos or gathering briefly
- Street vendors, performers, and event staff in designated areas during permitted hours
- Scheduled events, markets, or performances with visible organization and crowd control
- Cleaning and maintenance staff with visible equipment during scheduled hours
- Vehicles, carts, or deliveries in marked service lanes or at permitted times
- People using fountains, transit entrances, and public facilities as intended

### Suspicious Activity Indicators (Level 1)
- Bag, package, or suitcase left unattended in a crowded area or near a structure
- Person climbing over fences, barriers, or into fountains or closed areas
- Person entering maintenance rooms, kiosks, or restricted areas without authorization
- Person moving through the crowd while repeatedly watching entrances, cameras, or security staff
- Person harassing, following, or aggressively approaching others in the crowd
- Group gathering that blocks an entrance, walkway, or emergency exit
- Person handling or tampering with public fixtures, lights, or signage
- Vandalism, graffiti, or deliberate damage to benches, planters, or equipment

### Critical Threat Indicators (Level 2)
- Weapons visible
- Physical aggression, fighting, or assault in progress
- Vehicle driving into a pedestrian area or toward a crowd
- Active robbery, mugging, or theft in progress
- Fire, smoke, or an explosion, or a person handling flammable materials
- Forced entry into a kiosk, vehicle, or locked structure
- Deliberate damage that endangers people, such as breaking glass into a crowd

### Assessment Guidance
Evaluate in this order:

1. **Crowd and setting:** a busy square with people passing through is normal. Judge each person by observable actions, not by crowd size.
2. **Unattended items:** an item left alone in a crowded area while people move away from it is Level 1 and warrants review, even if no one is visible near it.
3. **Restricted access:** climbing barriers, entering closed structures, or reaching into fountains and service areas is Level 1 unless force or damage is visible.
4. **Behavior:** following, harassing, or aggressively approaching others, or repeatedly watching cameras and exits, is Level 1.
5. **Escalate to Level 2** for weapons, violence, a vehicle driven into a crowd, fire, or active robbery.

Performers, vendors, and crowds are expected in a public square. Review the actions of individuals rather than the presence of a crowd."""

ROAD_TRAFFIC_PROMPT = """### Normal Activity Indicators (Level 0)
- Continuous vehicle flow in marked lanes, including congestion at peak hours
- Lane changes, merges, and vehicles entering or leaving the road at ramps
- Emergency vehicles passing with lights or sirens
- Roadside maintenance or construction with cones, signs, and visible workers
- Pedestrians or cyclists crossing at marked crossings or using the shoulder
- Vehicles stopped briefly at lights, tolls, or for a passenger
- Public transport buses stopping at designated stops

### Suspicious Activity Indicators (Level 1)
- Vehicle stopped in a travel lane or on the shoulder for an extended period without hazards or signals
- Person walking along the roadway, hard shoulder, or median outside a work zone
- Vehicle making repeated passes or circling the same stretch of road
- Person removing or swapping plates, or tampering with a parked or stopped vehicle
- Debris, cargo, or an object left in a travel lane
- Vehicle driving significantly below the flow of traffic or weaving between lanes
- Person approaching stopped vehicles on foot to sell, beg, or confront drivers

### Critical Threat Indicators (Level 2)
- Collision, rollover, or vehicle fire in progress
- Person struck or lying in the roadway
- Wrong-way driving at speed, or a vehicle driving against traffic
- Weapons visible, or violence between people at a roadside stop
- Active robbery, carjacking, or theft in progress
- Hazardous cargo spill, or a load that has fallen into traffic
- Deliberate blocking of the road that endangers other drivers

### Assessment Guidance
Evaluate in this order:

1. **Traffic flow:** steady flow, congestion, and lane changes are normal. Repeated passes or circling are not.
2. **Stopped vehicles:** a brief stop for traffic or a passenger is normal. A vehicle stopped in a lane or on the shoulder for an extended time is Level 1.
3. **People on the roadway:** a person walking along a highway or shoulder outside a work zone is Level 1 because of the danger, regardless of intent.
4. **Road hazards:** debris, cargo, or objects in a travel lane are Level 1 and should be reviewed quickly.
5. **Escalate to Level 2** for a collision, a person struck, wrong-way driving, fire, weapons, violence, or active robbery.

Roadworks, emergency vehicles, and congestion are expected. Focus on stopped vehicles, people on the roadway, and hazards that block traffic."""

GENERIC_PROMPT = """### Normal Activity Indicators (Level 0)
- People, vehicles, and animals appearing and moving through the scene
- Movement with a clear purpose, such as walking along a path or driving through
- Known or verified people
- Routine activity that stays within public or shared areas
- Brief passes through the frame with no interaction with doors, vehicles, or stored items

### Suspicious Activity Indicators (Level 1)
- Unidentified person lingering in one area without a visible purpose
- Attempting to open doors, windows, gates, or vehicles
- Carrying items away from the area where they were stored
- Attempting to conceal actions or items from view
- Presence at unusual hours combined with otherwise questionable behavior
- Examining or tampering with equipment, locks, or fixtures

### Critical Threat Indicators (Level 2)
- Weapons visible
- Forced entry in progress
- Physical aggression or violence
- Active theft or property damage in progress

### Assessment Guidance
Evaluate in this order:

1. **If person is verified/known** → Level 0 unless a Level 2 indicator is visible
2. **If person is unidentified:**
   - Clear purpose with no interaction with property → Level 0
   - Lingering, testing access, or carrying items away → Level 1
3. **Escalate to Level 2 if:** Weapons, forced entry, violence, or active theft is visible

This template makes no assumption about the kind of location. Base the assessment on observable actions first. Time of day and location are supporting signals, not sufficient on their own."""


ACTIVITY_CONTEXTS: dict[str, ActivityContext] = {
    "residential_exterior": ActivityContext(
        name="residential_exterior",
        title="Residential exterior",
        description="House, yard, driveway, porch, or street-facing camera.",
        prompt=RESIDENTIAL_EXTERIOR_PROMPT,
        concerns=(),
    ),
    "indoor_office": ActivityContext(
        name="indoor_office",
        title="Indoor office",
        description="Open office, desks, meeting rooms, and shared work areas.",
        prompt=INDOOR_OFFICE_PROMPT,
        concerns=(
            "Unidentified person in the office outside working hours",
            "Equipment, monitors, or laptops moved away from a desk",
            "Desk drawers, cabinets, or screens accessed away from the owner's workspace",
        ),
    ),
    "indoor_home": ActivityContext(
        name="indoor_home",
        title="Indoor home",
        description="Rooms, hallways, and entry points inside a home.",
        prompt=INDOOR_HOME_PROMPT,
        concerns=(
            "Unidentified person inside the home",
            "Person testing doors, windows, or handles",
            "Items being carried out of the home",
        ),
    ),
    "retail": ActivityContext(
        name="retail",
        title="Retail store",
        description="Sales floor, shelves, checkout, and stockroom access.",
        prompt=RETAIL_PROMPT,
        concerns=(
            "Concealment of merchandise",
            "Person lingering without shopping or purchasing",
            "Entry into staff-only areas, especially after closing",
        ),
    ),
    "parking_lot": ActivityContext(
        name="parking_lot",
        title="Parking lot",
        description="Surface lot, garage, and vehicle staging areas.",
        prompt=PARKING_LOT_PROMPT,
        concerns=(
            "Person checking door handles or windows of multiple vehicles",
            "Person loitering between parked vehicles at night",
            "Tools or equipment carried near vehicles without a work context",
        ),
    ),
    "warehouse": ActivityContext(
        name="warehouse",
        title="Warehouse",
        description="Storage areas, loading docks, and forklift routes.",
        prompt=WAREHOUSE_PROMPT,
        concerns=(
            "Unverified person in restricted storage areas",
            "Goods moved outside the scheduled loading window",
            "Loading doors or gates left open and unattended",
        ),
    ),
    "subway_station": ActivityContext(
        name="subway_station",
        title="Subway station",
        description="Platforms, gates, passages, and track areas of a transit station.",
        prompt=SUBWAY_STATION_PROMPT,
        concerns=(
            "Person on the tracks or beyond the platform edge",
            "Person remaining inside the station after closing",
            "Unattended item left on a platform or in a passage",
            "Person entering staff-only rooms, tunnels, or equipment areas",
        ),
    ),
    "plaza": ActivityContext(
        name="plaza",
        title="Public plaza",
        description="Open squares, pedestrian areas, and public gathering spaces.",
        prompt=PLAZA_PROMPT,
        concerns=(
            "Unattended bag or package left in a crowded area",
            "Person climbing barriers or entering closed or restricted areas",
            "Crowd surge, fighting, or harassment in a dense crowd",
        ),
    ),
    "road_traffic": ActivityContext(
        name="road_traffic",
        title="Road traffic",
        description="Highways, arterial roads, and continuous vehicle traffic.",
        prompt=ROAD_TRAFFIC_PROMPT,
        concerns=(
            "Vehicle stopped in a lane or on the shoulder for an extended time",
            "Person walking along the roadway or hard shoulder",
            "Collision, debris, or a hazard blocking traffic lanes",
        ),
    ),
    "generic": ActivityContext(
        name="generic",
        title="Generic",
        description="Any location, judged only on observable actions.",
        prompt=GENERIC_PROMPT,
        concerns=(),
    ),
}


def _context_name(name: str | Enum) -> str:
    if isinstance(name, Enum):
        return str(name.value)
    return name


def activity_context_catalog() -> list[dict[str, object]]:
    """Return the built-in templates in registration order for the config UI.

    The prompt text is only defined here, so the UI can show exactly what will
    be sent to the model instead of keeping a second copy in the frontend.
    """
    return [
        {
            "name": context.name,
            "title": context.title,
            "description": context.description,
            "prompt": context.prompt,
            "concerns": list(context.concerns),
        }
        for context in ACTIVITY_CONTEXTS.values()
    ]


def resolve_activity_context(
    name: str | Enum | None,
    custom: dict[str, str] | None = None,
) -> ActivityContext | None:
    """Resolve an activity context name to its template.

    Built-in templates win over custom templates with the same name. Returns
    None when the name is not defined anywhere.
    """
    if name is None:
        return None

    key = _context_name(name)
    context = ACTIVITY_CONTEXTS.get(key)
    if context is not None:
        return context

    if custom and key in custom:
        return ActivityContext(
            name=key,
            title=key,
            description="Custom activity context template.",
            prompt=custom[key],
        )

    return None


def available_activity_context_names(custom: dict[str, str] | None = None) -> list[str]:
    """Return every selectable activity context name, sorted."""
    names = set(ACTIVITY_CONTEXTS)
    if custom:
        names.update(custom)
    return sorted(names)
