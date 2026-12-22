from contextlib import redirect_stdout
import io
import json
import unittest
from unittest.mock import patch

from tablet import list_networks, main, select_adapter


def address(bind, adapter, index, gateways=(), *, physical=True):
    return {"bind": bind, "prefix": 24, "adapter": adapter, "index": index,
            "physical": physical, "gateways": gateways}


class WindowsTabletNetworkTests(unittest.TestCase):
    def test_network_list_only_exposes_eligible_physical_addresses(self):
        rows = [
            address("192.168.1.23", "Wi-Fi", 4, ["192.168.1.1"]),
            address("10.0.0.7", "Ethernet", 5, ["10.0.1.1"]),
            address("172.25.12.14", "Hyper-V", 7, ["172.25.12.1"], physical=False),
            address("203.0.113.2", "Public IP", 13, ["203.0.113.1"]),
            address("192.168.2.255", "Broadcast", 14),
        ]
        with patch("tablet.read_windows_adapters", return_value=rows):
            self.assertEqual(list_networks(), [
                {"bind": "192.168.1.23", "network": "192.168.1.0/24", "adapter": "Wi-Fi",
                 "index": 4, "hasGateway": True},
                {"bind": "10.0.0.7", "network": "10.0.0.0/24", "adapter": "Ethernet",
                 "index": 5, "hasGateway": False},
            ])
        self.assertEqual(select_adapter(rows)["index"], 4)
        self.assertEqual(select_adapter(rows, "10.0.0.7", "10.0.0.0/24")["index"], 5)

    def test_two_physical_gateways_need_an_explicit_choice(self):
        rows = [address("192.168.1.23", "Wi-Fi", 4, ["192.168.1.1"]),
                address("10.0.0.7", "Ethernet", 5, ["10.0.0.1"])]
        with self.assertRaisesRegex(ValueError, "one physical IPv4 adapter"):
            select_adapter(rows)
        self.assertEqual(select_adapter(rows, "10.0.0.7", "10.0.0.0/24")["index"], 5)

    def test_multiple_gateways_on_one_adapter_also_need_an_explicit_choice(self):
        rows = [address("192.168.1.23", "Wi-Fi", 4, ["192.168.1.1", "192.168.1.2"])]
        with self.assertRaisesRegex(ValueError, "one physical IPv4 adapter"):
            select_adapter(rows)
        self.assertEqual(select_adapter(rows, "192.168.1.23", "192.168.1.0/24")["index"], 4)

    def test_cli_lists_networks_without_campaign_data_or_listening(self):
        rows = [address("192.168.1.23", "Wi-Fi", 4, ["192.168.1.1"])]
        with (patch("tablet.read_windows_adapters", return_value=rows),
              patch("tablet.tablet_campaigns", side_effect=AssertionError("loaded campaigns")),
              patch("tablet.TabletListener", side_effect=AssertionError("opened a listener")),
              patch("sys.argv", ["tablet.py", "--list-networks"]),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(main(), 0)
        self.assertEqual(json.loads(output.getvalue())[0]["bind"], "192.168.1.23")


if __name__ == "__main__":
    unittest.main()
