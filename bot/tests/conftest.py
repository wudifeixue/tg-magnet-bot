import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
tmp = tempfile.mkdtemp()
os.environ.update(DATA=tmp + "/data", DOWNLOADS=tmp + "/dl", BOT_TOKEN="1:x", GROUP_ID="-1001", TELEGRAM_API_ID="1",
                  TELEGRAM_API_HASH="x", PART_MB="4")
os.makedirs(tmp + "/dl")
