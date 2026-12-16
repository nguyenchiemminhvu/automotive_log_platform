import sys, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.processing import match_record
from app.parsers import detect_format, _someip, iter_dlt
import re, struct
class CoreTests(unittest.TestCase):
 def test_named_capture(self):
  m=match_record(re.compile(r"(?P<timestamp>\d+).*?lat: (?P<lat>[-+]?\d+\.\d+)"),"100 [GNSS] lat: 10.25")
  self.assertEqual(m["timestamp"],100); self.assertEqual(m["lat"],10.25)
 def test_binary_event(self): self.assertEqual(match_record(re.compile("GNSS shutdown"),"GNSS shutdown"),{"event":1})
 def test_list_capture(self): self.assertEqual(match_record(re.compile(r"cpu: (?P<cpu>[0-9., ]+)"),"cpu: 1.0, 2.5" )["cpu"],[1.0,2.5])
 def test_detect(self): self.assertEqual(detect_format("x.dlt"),"DLT")

 def test_dlt_fixture_decodes_gnss_fields(self):
  fixture=Path(__file__).parent / "fixtures" / "gnss_positioning.dlt"
  rows=list(iter_dlt(fixture))
  self.assertEqual(len(rows),5)
  first_text,first_meta=rows[0]
  self.assertIn("[GNSS]",first_text)
  self.assertIn("LAT=16.0544",first_text)
  self.assertEqual(first_meta["application_id"],"GNSS")
  self.assertEqual(first_meta["context_id"],"POS")
  self.assertAlmostEqual(first_meta["fields"]["LAT"],16.0544)
  self.assertAlmostEqual(first_meta["fields"]["LON"],108.2022)
  self.assertEqual(first_meta["fields"]["SATS"],4)
  self.assertEqual(first_meta["timestamp"],"2026-12-17T04:01:15.000000Z")
  self.assertEqual(rows[1][1]["message_timestamp_seconds"],1.0)

 def test_someip_header(self):
  payload=struct.pack(">HHIHHBBBB",0x1234,0x0001,8,1,2,1,1,0,0)
  self.assertEqual(_someip(payload)["service_id"],"0x1234")
if __name__=="__main__": unittest.main()
