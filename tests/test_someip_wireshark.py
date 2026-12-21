import unittest
from io import BytesIO

from backend.someip_wireshark import parse


def profile(folder="db", **tables):
    return [(f"{folder}/SOMEIP_{name}", BytesIO(data.encode())) for name, data in tables.items()]


class WiresharkTests(unittest.TestCase):
    def test_ordered_members_and_typed_response(self):
        files = profile(
            service_identifiers='\ufeff# comment\n"1234","Climate"\n',
            method_event_identifiers='"1234","0011","Read, current"\n',
            parameter_list=("1234,11,12,80,FALSE,2,1,tail,1,10,x\n"
                            "1234,11,12,0,FALSE,1,0,request,1,A,x\n"
                            "1234,11,12,80,FALSE,2,0,sample,6,0,x\n"),
            parameter_base_types="0000000A,byte,uint8,TRUE,8,8\n00000010,x,sint16,FALSE,16,16\n",
            parameter_typedefs="0,Alias,4,B\n",
            parameter_structs="".join(f"B,Frame,0,0,FALSE,11,{i},n{i},1,A,x\n" for i in (0, 1, 10, *range(2, 10))),
        )
        layouts = {item["message_type"]: item for item in parse(files)}
        self.assertEqual(layouts[0]["fields"][0]["path"], "request")
        response = layouts[0x80]
        self.assertEqual((response["service_id"], response["method_id"], response["interface_version"]),
                         (0x1234, 0x11, 12))
        self.assertEqual((response["service"], response["method"]), ("Climate", "Read, current"))
        self.assertEqual(response["fields"][10]["path"], "sample.n10")
        self.assertEqual(response["fields"][11], dict(path="tail", offset=11, type="i16", endian="little"))

    def test_fixed_dimensions_nested_structs_and_enum_keys(self):
        files = profile(
            parameter_list="1,8C37,1,2,FALSE,1,0,batch,4,E,x\n",
            parameter_base_types="0,Number,float32,FALSE,32,32\n1,Byte,uint8,TRUE,8,8\n",
            parameter_structs=("E,Batch,16,0,FALSE,2,0,tag,2,0,x\n"
                               "E,Batch,16,0,FALSE,2,1,items,3,0,x\n"
                               "F,Item,0,0,FALSE,2,1,state,7,10,x\n"
                               "F,Item,0,0,FALSE,2,0,value,1,0,x\n"),
            parameter_strings="0,Tag,utf-8,FALSE,3,0,TRUE,0\n",
            parameter_arrays="0,Grid,4,F,2,x,1,3,3,0,0\n0,Grid,4,F,2,x,0,2,2,0,0\n",
            parameter_enums="10,State,1,1,2,10,Valid\n10,State,1,1,2,FF,Invalid\n",
        )
        layout, = parse(files)
        self.assertEqual(layout["fields"][6], dict(path="batch.items[1][0].value", type="f32", offset=20,
                                                   endian="little"))
        self.assertEqual(layout["fields"][-1], dict(path="batch.items[1][2].state", type="u8", offset=34,
                                                    endian="big", values={"16": "Valid", "255": "Invalid"}))

    def test_unknown_sizes_stop_at_first_unsafe_offset(self):
        for kind, reason in [(2, "string"), (3, "array"), (4, "recursive"), (5, "union"), (6, "unresolved")]:
            with self.subTest(kind=kind):
                files = profile(
                    parameter_list=("1,2,1,0,FALSE,3,0,first,1,0,x\n"
                                    f"1,2,1,0,FALSE,3,1,body,{kind},0,x\n"
                                    "1,2,1,0,FALSE,3,2,tail,1,0,x\n"),
                    parameter_base_types="0,Word,uint32,TRUE,32,32\n",
                    parameter_strings="0,Text,utf-8,TRUE,16,32,TRUE,0\n",
                    parameter_arrays="0,List,1,0,1,x,0,0,5,32,0\n",
                    parameter_structs="0,Loop,0,0,FALSE,1,0,again,4,0,x\n",
                )
                layout, = parse(files)
                self.assertIn(reason, layout["warning"])
                self.assertEqual([field["path"] for field in layout["fields"]], ["first"])

    def test_expansion_bound_and_profile_local_ids(self):
        args = dict(parameter_list="1,2,1,0,FALSE,1,0,data,3,0,x\n",
                    parameter_arrays="0,List,1,0,1,x,0,10000000,10000000,0,0\n")
        first, second = parse(profile("one", parameter_base_types="0,X,uint16,TRUE,16,16\n", **args)
                              + profile("two", **args))
        self.assertEqual(len(first["fields"]), 512)
        self.assertEqual(first["fields"][-1]["offset"], 1022)
        self.assertIn("512", first["warning"])
        self.assertEqual(second["fields"], [])
        self.assertIn("SOMEIP_parameter_base_types", second["warning"])

    def test_nested_wtlv_does_not_expose_declared_member_order(self):
        files = profile(
            parameter_list="1,2,1,2,FALSE,1,0,msg,4,0,x\n",
            parameter_base_types="0,Word,uint16,TRUE,16,16\n",
            parameter_structs=("0,Msg,0,0,FALSE,3,0,first,1,0,x\n"
                               "0,Msg,0,0,FALSE,3,1,options,4,1,x\n"
                               "0,Msg,0,0,FALSE,3,2,last,1,0,x\n"
                               "1,Options,0,0,TRUE,1,42,option,1,0,x\n"),
        )
        layout, = parse(files)
        self.assertEqual([field["path"] for field in layout["fields"]], ["msg.first"])
        self.assertIn("WTLV", layout["warning"])

    def test_invalid_numeric_column_reports_file_and_row(self):
        for key in ("1,2,AA,2", "1,2,256,2", "1,2,1,100", "1,10000,1,2"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "SOMEIP_parameter_list:2"):
                list(parse(profile(parameter_list=f"# header\n{key},FALSE,1,0,x,1,0,y\n")))
