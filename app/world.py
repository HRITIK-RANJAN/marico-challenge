"""`World` bundles the shared services every call needs: data, live stock, records, order book."""
from pathlib import Path

from app import config
from app.data import DataStore
from app.inventory import Inventory
from app.orders import OrderBook
from app.records import Records


class World:
    def __init__(self, data_file: Path = config.DATA_FILE, out_dir: Path = config.OUT_DIR):
        self.store = DataStore(data_file)
        self.inventory = Inventory(self.store)
        self.records = Records(out_dir)
        self.orders = OrderBook(out_dir)
        self.out_dir = out_dir

    def reset(self) -> None:
        """Back to the workbook snapshot: fresh stock, no orders, no recorded events."""
        self.inventory = Inventory(self.store)
        self.records.clear()
        self.orders.clear()
