from datetime import datetime, timezone


GENRES = (
    (15, "Electronic", None), (182, "House", 15), (181, "Techno", 15),
    (21, "Hip-Hop", None), (4, "Jazz", None),
)
ARTISTS = ("Amber Transit", "Signal District", "North Tempo", "Juniper Rooms", "Low Atlas", "City Current")
# The row number is the stable ordinal used by the fixture's sets.
TRACKS = (
    ("Night Signal", 125, .78, (182,)),
    ("Amber Circuit", 124, .77, (182,)),
    ("Blue Meter", 126, .81, (181,)),
    ("Late Platform", 122, .70, (182,)),
    ("Recurring Light", 123, .75, (182,)),
    ("Tidal Relay", 127, .83, (182, 181)),
    ("Return Track", 126, .77, (182,)),
    ("Small Hours", 125.5, .73, (181,)),
    ("Spare Room", 124.5, .79, (15,)),
    ("Arc Runner", 128, .70, (182,)),
    ("Concrete Radio", 127.5, .88, (181,)),
    ("Side Current", 126, .80, (182,)),
    ("Switch Point", 122.5, .71, (181,)),
    ("Candle Engine", 123.5, .76, (15,)),
    ("Quiet Relay", 127, .74, (182,)),
    ("Pocket Weather", 121, .65, (4,)),
    ("Static Avenue", 131, .84, (181,)),
    ("Cross Fade", 119, .66, (182,)),
    ("Cassette Walk", 94, .42, (21,)),
    ("After Rain", 106, .63, (4,)),
    ("Underpass", 135, .86, (181,)),
    ("Harbor Cut", 116, .58, (15,)),
    ("Window Seat", None, None, (4,)),
    ("Loose Contact", 126, .74, (15,)),
)
PARTIAL_TRACK = 24
SOURCE_TRACK_OFFSET = 10_000
DEMO_DRAFT_NAME = "Warehouse Warmup"
DEMO_AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)

# Sets 3 and 4 tie at the third-most-recent cutoff used by the demo.
COMPLETED_SETS = (
    (1, (16, 17, 22), (3, 4)),
    (2, (2, 3, 21), (5, 4)),
    (3, (4, 3, 21), (4, 3)),
    (3, (18, 20, 22), (2, 4)),
    (4, (3, 17, 20), (5, None)),
    (4, (18, 12, 24), (4, 5)),
)
DRAFT_ORDER = (15, 1)
