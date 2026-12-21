import unittest
from io import BytesIO

from backend.someip_arxml import parse


_BASE = "/AUTOSAR_Platform/BaseTypes"
_WIRE = """
<DATA-TRANSFORMATION-SET><SHORT-NAME>Wire</SHORT-NAME>
  <TRANSFORMATION-TECHNOLOGYS>
    <TRANSFORMATION-TECHNOLOGY><SHORT-NAME>Serializer</SHORT-NAME>
      <BUFFER-PROPERTIES><HEADER-LENGTH>64</HEADER-LENGTH></BUFFER-PROPERTIES>
      <PROTOCOL>SOMEIP</PROTOCOL><TRANSFORMATION-DESCRIPTIONS><SOMEIP-TRANSFORMATION-DESCRIPTION>
        <ALIGNMENT>8</ALIGNMENT><BYTE-ORDER>MOST-SIGNIFICANT-BYTE-LAST</BYTE-ORDER>
        <INTERFACE-VERSION>1</INTERFACE-VERSION>
      </SOMEIP-TRANSFORMATION-DESCRIPTION></TRANSFORMATION-DESCRIPTIONS>
    </TRANSFORMATION-TECHNOLOGY>
    <TRANSFORMATION-TECHNOLOGY><SHORT-NAME>Protection</SHORT-NAME>
      <BUFFER-PROPERTIES><HEADER-LENGTH>32</HEADER-LENGTH></BUFFER-PROPERTIES>
      <PROTOCOL>E2E</PROTOCOL><TRANSFORMATION-DESCRIPTIONS><END-TO-END-TRANSFORMATION-DESCRIPTION>
        <OFFSET>64</OFFSET><UPPER-HEADER-BITS-TO-SHIFT>64</UPPER-HEADER-BITS-TO-SHIFT>
      </END-TO-END-TRANSFORMATION-DESCRIPTION></TRANSFORMATION-DESCRIPTIONS>
    </TRANSFORMATION-TECHNOLOGY>
  </TRANSFORMATION-TECHNOLOGYS>
</DATA-TRANSFORMATION-SET>"""


def document(elements, package="V2", folder="app"):
    xml = f'''<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>
      <AR-PACKAGE><SHORT-NAME>{package}</SHORT-NAME><ELEMENTS>{elements}</ELEMENTS></AR-PACKAGE>
    </AR-PACKAGES></AUTOSAR>'''
    return f"{folder}/source.arxml", BytesIO(xml.encode())


def metadata(mid):
    kind = "Event" if mid >= 32768 else "Method"
    return f'''<ADMIN-DATA><SDGS><SDG GID="SYMPHONY_SOMEIPFEATURE_DATA">
      <SDG GID="Service"><SD GID="ServiceIdentifier">0x155</SD><SD GID="Name">Meter</SD></SDG>
      <SDG GID="SomeipFeature"><SD GID="Type">{kind}</SD><SD GID="Id">{mid}</SD><SD GID="Name">read</SD></SDG>
    </SDG></SDGS></ADMIN-DATA>'''


def signal(kind="NOTIFICATION", mid=32772, version=2, protected=False, length=None):
    e2e = """<END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL>
        <TRANSFORMER-REF>/Common/Wire/Protection</TRANSFORMER-REF>
      </END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL>""" if protected else ""
    size = f"<LENGTH>{length}</LENGTH>" if length is not None else ""
    return f'''<I-SIGNAL><SHORT-NAME>sig</SHORT-NAME>{metadata(mid)}{size}
      <TRANSFORMATION-I-SIGNAL-PROPSS><SOMEIP-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL>
        <TRANSFORMER-REF>/Common/Wire/Serializer</TRANSFORMER-REF>
        <INTERFACE-VERSION>{version}</INTERFACE-VERSION><MESSAGE-TYPE>{kind}</MESSAGE-TYPE>
      </SOMEIP-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL>{e2e}</TRANSFORMATION-I-SIGNAL-PROPSS>
    </I-SIGNAL>'''


def sender(ref, mid=32772):
    return f'''<VARIABLE-DATA-PROTOTYPE><SHORT-NAME>data</SHORT-NAME>{metadata(mid)}
      <TYPE-TREF>{ref}</TYPE-TREF></VARIABLE-DATA-PROTOTYPE>'''


def member(name, ref, extra=""):
    return f'''<IMPLEMENTATION-DATA-TYPE-ELEMENT><SHORT-NAME>{name}</SHORT-NAME>
      <CATEGORY>TYPE_REFERENCE</CATEGORY>{extra}<SW-DATA-DEF-PROPS>
        <IMPLEMENTATION-DATA-TYPE-REF>{ref}</IMPLEMENTATION-DATA-TYPE-REF>
      </SW-DATA-DEF-PROPS></IMPLEMENTATION-DATA-TYPE-ELEMENT>'''


def record(members, category="STRUCTURE"):
    return f'''<IMPLEMENTATION-DATA-TYPE><SHORT-NAME>Record</SHORT-NAME><CATEGORY>{category}</CATEGORY>
      <SUB-ELEMENTS>{members}</SUB-ELEMENTS></IMPLEMENTATION-DATA-TYPE>'''


def layouts(*files):
    return list(parse([*files, document(_WIRE, "Common", "wire")]))


class ArxmlTests(unittest.TestCase):
    def test_split_versioned_events_with_mapping_enum_and_protection(self):
        types = """<DATA-TYPE-MAP><APPLICATION-DATA-TYPE-REF>/V2/App</APPLICATION-DATA-TYPE-REF>
          <IMPLEMENTATION-DATA-TYPE-REF>/V2/Record</IMPLEMENTATION-DATA-TYPE-REF></DATA-TYPE-MAP>
          <SW-BASE-TYPE><SHORT-NAME>Signed</SHORT-NAME><BASE-TYPE-SIZE>16</BASE-TYPE-SIZE>
            <BASE-TYPE-ENCODING>2C</BASE-TYPE-ENCODING></SW-BASE-TYPE>
          <COMPU-METHOD><SHORT-NAME>Mode</SHORT-NAME><CATEGORY>TEXTTABLE</CATEGORY>
            <COMPU-INTERNAL-TO-PHYS><COMPU-SCALES><COMPU-SCALE>
              <LOWER-LIMIT>7</LOWER-LIMIT><UPPER-LIMIT>7</UPPER-LIMIT><COMPU-CONST><VT>Active</VT></COMPU-CONST>
            </COMPU-SCALE></COMPU-SCALES></COMPU-INTERNAL-TO-PHYS></COMPU-METHOD>"""
        array = """<ARRAY-SIZE>2</ARRAY-SIZE><ARRAY-SIZE-SEMANTICS>FIXED-SIZE</ARRAY-SIZE-SEMANTICS>"""
        types += record(member("mode", _BASE + "/uint8", "<COMPU-METHOD-REF>/V2/Mode</COMPU-METHOD-REF>")
                        + "<IMPLEMENTATION-DATA-TYPE-ELEMENT><SHORT-NAME>samples</SHORT-NAME>"
                        + "<CATEGORY>ARRAY</CATEGORY><SUB-ELEMENTS>" + member("element", "/V2/Signed", array)
                        + "</SUB-ELEMENTS></IMPLEMENTATION-DATA-TYPE-ELEMENT>")
        old = sender("/V2/App") + signal(protected=True, length=136)
        new = sender(_BASE + "/float32") + signal(version=3, length=96)
        rows = layouts(document(new, "V3", "other"), document(old), document(types, folder="types"),
                       document(old, folder="boot"), document(types + "\n", folder="more"))
        self.assertEqual(len(rows), 2)
        first, second = sorted(rows, key=lambda item: item["interface_version"])
        self.assertEqual((first["service_id"], first["method_id"], first["interface_version"], first["message_type"]),
                         (0x155, 0x8004, 2, 2))
        self.assertEqual(first["fields"], [
            dict(path="data.mode", type="u8", offset=4, endian="little", values={"7": "Active"}),
            dict(path="data.samples[0]", type="i16", offset=5, endian="little"),
            dict(path="data.samples[1]", type="i16", offset=7, endian="little"),
        ])
        self.assertEqual(second["fields"], [dict(path="data", type="f32", offset=0, endian="little")])

    def test_signal_never_borrows_a_different_versions_payload(self):
        row, = layouts(document(sender(_BASE + "/uint32"), "V2"), document(signal(version=3), "V3"))
        self.assertEqual(row["interface_version"], 3)
        self.assertEqual(row["fields"], [])
        self.assertIn("version", row["warning"])

    def test_missing_protection_definition_does_not_imply_offset_zero(self):
        event = sender(_BASE + "/uint32") + signal(protected=True)
        row, = list(parse([document(event), document(_WIRE.replace(">Protection<", ">Other<"), "Common")]))
        self.assertEqual(row["fields"], [])
        self.assertIn("E2E", row["warning"])

    def test_request_response_inout_and_fire_and_forget(self):
        args = "".join(f'''<ARGUMENT-DATA-PROTOTYPE><SHORT-NAME>{name}</SHORT-NAME>
            <TYPE-TREF>{_BASE}/{base}</TYPE-TREF><DIRECTION>{direction}</DIRECTION>
            </ARGUMENT-DATA-PROTOTYPE>''' for name, base, direction in (
                ("index", "uint32", "IN"), ("mode", "uint8", "INOUT"), ("reading", "float64", "OUT")))
        op = f"<CLIENT-SERVER-OPERATION>{metadata(4)}<ARGUMENTS>{args}</ARGUMENTS></CLIENT-SERVER-OPERATION>"
        xml = op + signal("REQUEST", 4) + signal("RESPONSE", 4) + sender(_BASE + "/sint8", 7)
        rows = layouts(document(xml + signal("REQUEST-NO-RETURN", 7)))
        self.assertEqual({r["message_type"]: [(f["path"], f["offset"]) for f in r["fields"]] for r in rows},
                         {0: [("index", 0), ("mode", 4)], 128: [("mode", 0), ("reading", 1)], 1: [("data", 0)]})

    def test_unresolved_dynamic_and_cyclic_members_stop_before_tail(self):
        dynamic = """<IMPLEMENTATION-DATA-TYPE><SHORT-NAME>Dynamic</SHORT-NAME><CATEGORY>STRUCTURE</CATEGORY>
          <DYNAMIC-ARRAY-SIZE-PROFILE>VSA_LINEAR</DYNAMIC-ARRAY-SIZE-PROFILE></IMPLEMENTATION-DATA-TYPE>"""
        for ref, reason in (("/Missing/uint16", "missing"), ("/V2/Dynamic", "variable"), ("/V2/Record", "cyclic")):
            with self.subTest(ref=ref):
                fields = member("start", _BASE + "/uint8") + member("unknown", ref) + member("tail", _BASE + "/uint8")
                row, = layouts(document(dynamic + record(fields) + sender("/V2/Record") + signal()))
                self.assertEqual([f["path"] for f in row["fields"]], ["data.start"])
                self.assertIn(reason, row["warning"])

    def test_large_fixed_array_stops_at_field_limit(self):
        arr = member("item", _BASE + "/uint16", "<ARRAY-SIZE>1000000000</ARRAY-SIZE>"
                     "<ARRAY-SIZE-SEMANTICS>FIXED-SIZE</ARRAY-SIZE-SEMANTICS>")
        row, = layouts(document(record(arr, "ARRAY") + sender("/V2/Record") + signal()))
        self.assertEqual(len(row["fields"]), 512)
        self.assertEqual(row["fields"][-1], dict(path="data[511]", type="u16", offset=1022, endian="little"))
        self.assertIn("512", row["warning"])

    def test_conflicting_type_or_incorrect_wire_size_cannot_produce_offsets(self):
        for rows in (layouts(document(sender(_BASE + "/uint32") + signal(length=72))),
                     layouts(document(sender("/V2/Record") + signal() + record(member("x", _BASE + "/uint8"))),
                             document(record(member("x", _BASE + "/uint16")), folder="boot"))):
            self.assertEqual(rows[0]["fields"], [])
            self.assertIn("warning", rows[0])

    def test_bad_xml_and_dtd_include_filename(self):
        unsafe = '<!DOCTYPE AUTOSAR [<!ENTITY x "expanded">]><AUTOSAR>&x;</AUTOSAR>'
        for raw, reason in ((b"<AUTOSAR>", "no element"), (unsafe.encode(), "DTD"), (unsafe.encode("utf-16"), "DTD")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, f"broken.arxml: .*{reason}"):
                list(parse([("broken.arxml", BytesIO(raw))]))

    def test_autosar_dummy_platform_stubs_do_not_clobber_standard_types(self):
        dummy = """<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>
          <AR-PACKAGE><SHORT-NAME>AUTOSAR_Platform</SHORT-NAME><AR-PACKAGES>
            <AR-PACKAGE><SHORT-NAME>BaseTypes</SHORT-NAME><ELEMENTS>
              <SW-BASE-TYPE><SHORT-NAME>uint32</SHORT-NAME></SW-BASE-TYPE>
            </ELEMENTS></AR-PACKAGE>
            <AR-PACKAGE><SHORT-NAME>ImplementationDataTypes</SHORT-NAME><ELEMENTS>
              <IMPLEMENTATION-DATA-TYPE><SHORT-NAME>uint32</SHORT-NAME><CATEGORY>VALUE</CATEGORY></IMPLEMENTATION-DATA-TYPE>
              <IMPLEMENTATION-DATA-TYPE><SHORT-NAME>boolean</SHORT-NAME><CATEGORY>VALUE</CATEGORY></IMPLEMENTATION-DATA-TYPE>
            </ELEMENTS></AR-PACKAGE>
          </AR-PACKAGES></AR-PACKAGE>
        </AR-PACKAGES></AUTOSAR>"""
        fields = (
            member("ticks", _BASE + "/uint32")
            + member("flag", "/AUTOSAR_Platform/ImplementationDataTypes/boolean")
        )
        row, = layouts(
            ("app/AUTOSAR_Dummy.arxml", BytesIO(dummy.encode())),
            document(record(fields) + sender("/V2/Record") + signal(length=104)),
        )
        self.assertNotIn("warning", row)
        self.assertEqual(
            [(f["path"], f["type"], f["offset"]) for f in row["fields"]],
            [("data.ticks", "u32", 0), ("data.flag", "u8", 4)],
        )
