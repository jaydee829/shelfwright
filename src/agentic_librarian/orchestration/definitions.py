from dagster import Definitions, load_assets_from_modules

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.orchestration import assets, jobs, sensors
from agentic_librarian.orchestration.scout_tiers import (  # noqa: F401 - the names this module has always offered
    create_completion_scout_manager,
    create_deep_scout_manager,
    create_fast_scout_manager,
    create_scout_manager,
)

all_assets = load_assets_from_modules([assets])


defs = Definitions(
    assets=all_assets,
    jobs=[jobs.enhance_job],
    sensors=[sensors.new_file_sensor],
    resources={
        "db_manager": DatabaseManager(),
        "scout_manager": create_scout_manager(),
    },
)
