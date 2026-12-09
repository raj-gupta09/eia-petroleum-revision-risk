"""Tests for EIA source-table parsers.

Fixtures are small synthetic excerpts that mirror the verified archive
structures in docs/expanded-extraction-plan.md. They are not data.
"""
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from eia_revision_risk.source_tables import (
    parse_psm_table25,
    parse_psm_table55,
    parse_wpsr_table4_crude,
    parse_wpsr_table5_motor_gasoline,
    parse_wpsr_table6,
)

TABLE4 = '''"STUB_1","12/30/11","12/23/11"
"Crude Oil","1,025.640","1,023.431"
"Commercial (Excluding SPR)","329.689","327.480"
"East Coast (PADD 1)","10.367","9.285"
"Midwest (PADD 2)","93.036","93.973"
"Cushing","29.296","29.909"
"Gulf Coast (PADD 3)","154.221","153.304"
"Rocky Mountain (PADD 4)","15.877","16.026"
"West Coast (PADD 5)","56.188","54.892"
"Alaska In-Transit","3.817","4.292"
"SPR","695.951","695.951"
'''

TABLE5 = '''"STUB_1","STUB_2","12/30/11","12/23/11"
"Motor Gasoline ","Total Motor Gasoline","220.193","217.714"
"Motor Gasoline ","East Coast (PADD 1)","56.738","57.751"
"Motor Gasoline ","Midwest (PADD 2)","51.538","50.041"
"Motor Gasoline ","Gulf Coast (PADD 3)","75.846","74.504"
"Motor Gasoline ","Rocky Mountain (PADD 4)","7.428","7.202"
"Motor Gasoline ","West Coast (PADD 5)","28.643","28.216"
"Motor Gasoline ","Finished Motor Gasoline","60.416","61.190"
"Motor Gasoline ","East Coast (PADD 1)","10.321","10.769"
'''

TABLE6 = '''"STUB_1","12/30/11","12/23/11"
"Distillate Fuel Oil","143.578","140.354"
"East Coast (PADD 1)","54.069","53.782"
"New England (PADD 1A)","11.976","11.360"
"Central Atlantic (PADD 1B)","30.100","31.132"
"Lower Atlantic (PADD 1C)","11.994","11.289"
"Midwest (PADD 2)","30.564","28.817"
"Gulf Coast (PADD 3)","41.476","40.496"
"Rocky Mountain (PADD 4)","4.017","3.779"
"West Coast (PADD 5)","13.453","13.480"
"15 ppm sulfur and Under","96.847","91.503"
"East Coast (PADD 1)","21.593","20.076"
"Kerosene-Type Jet Fuel","41.410","41.155"
"East Coast (PADD 1)","9.243","9.240"
"Midwest (PADD 2)","8.460","8.265"
"Gulf Coast (PADD 3)","13.426","13.983"
"Rocky Mountain (PADD 4)","0.587","0.546"
"West Coast (PADD 5)","9.695","9.121"
"Propane/Propylene","55.176","56.178"
"East Coast (PADD 1)","5.645","5.678"
"New England (PADD 1A)","0.727","0.837"
"Central Atlantic (PADD 1B)","3.183","3.109"
"Lower Atlantic (PADD 1C)","1.736","1.731"
"Midwest (PADD 2)","23.107","23.330"
"Gulf Coast (PADD 3)","24.429","25.064"
"PADDs 4 and 5","1.994","2.107"
"Propylene (Total U.S. Nonfuel Use)","5.481","5.275"
'''

PSM55_EARLY = '''"STUB_1","1","2","3","4","5","U.S. Total"
"Crude Oil","11,811","99,612","902,451","14,982","56,148","1,085,004"
"Refinery","10,875","13,002","48,504","2,060","22,873","97,314"
"Propane/Propylene","3,981","16,490","18,561","325","1,040","40,397"
"Refinery","271","1,468","2,004","52","123","3,918"
"Motor Gasoline Blending Components","47,521","27,146","55,442","2,380","26,340","158,829"
"Finished Motor Gasoline","7,625","22,381","18,090","4,231","4,037","56,364"
"Kerosene-Type Jet Fuel","11,302","6,536","13,876","555","9,993","42,262"
"Distillate Fuel Oil","51,970","27,522","47,633","3,894","12,639","143,658"
'''

PSM55_LATE = '''"STUB_1","1","2","3","4","5","U.S. Total"
"Propane","9,070","27,108","55,855","3,186","2,794","98,013"
"Propane, Fractionated and Ready for Sale","7,913","21,176","35,487","1,537","2,607","68,720"
"Propylene","137","413","776","2","13","1,341"
"Motor Gasoline Blending Components","52,709","40,394","76,867","6,331","26,210","202,510"
"Finished Motor Gasoline","3,085","3,392","6,561","877","2,114","16,030"
"Kerosene-Type Jet Fuel","10,271","6,855","11,902","942","9,565","39,535"
"Distillate Fuel Oil","25,740","27,112","42,538","3,716","11,327","110,433"
'''

PSM25 = '''"STUB_1","STUB_2","1","2","3","4","5","Total","Daily Average"
"Supply","Field Production","657","23,351","99,360","10,935","34,429","168,732","5,624"
"Disposition","Refinery Inputs","33,501","104,065","232,323","17,285","73,779","460,953","15,365"
"Ending Stocks","Total","11,811","99,612","902,451","14,982","56,148","1,085,004","--"
"Ending Stocks","Commercial","11,811","99,612","175,920","14,982","56,148","358,473","--"
'''


class WpsrParserTests(unittest.TestCase):
    def test_table4_crude_skips_cushing_and_alaska(self):
        result = parse_wpsr_table4_crude(TABLE4)
        self.assertEqual(result["US"], 329689.0)
        self.assertEqual(result["PADD 3"], 154221.0)
        self.assertEqual(result["PADD 5"], 56188.0)
        self.assertEqual(len(result), 6)

    def test_table5_first_block_only(self):
        result = parse_wpsr_table5_motor_gasoline(TABLE5)
        self.assertEqual(result["US"], 220193.0)
        self.assertEqual(result["PADD 1"], 56738.0)

    def test_table6_blocks_and_combined_padd45(self):
        distillate = parse_wpsr_table6(TABLE6, "Distillate Fuel Oil")
        self.assertEqual(distillate["PADD 1"], 54069.0)
        jet = parse_wpsr_table6(TABLE6, "Kerosene-Type Jet Fuel")
        self.assertEqual(jet["US"], 41410.0)
        propane = parse_wpsr_table6(TABLE6, "Propane/Propylene")
        self.assertEqual(propane["PADD 4+5"], 1994.0)
        self.assertNotIn("PADD 4", propane)
        self.assertNotIn("PADD 5", propane)


class PsmParserTests(unittest.TestCase):
    def test_table55_early_combined_propane(self):
        result = parse_psm_table55(PSM55_EARLY)
        self.assertEqual(result["propane_propylene"]["US"], 40397.0)
        self.assertEqual(result["motor_gasoline"]["US"], 158829.0 + 56364.0)
        self.assertEqual(result["distillate"]["PADD 1"], 51970.0)

    def test_table55_late_separate_propane_plus_propylene(self):
        result = parse_psm_table55(PSM55_LATE)
        self.assertEqual(result["propane_propylene"]["US"], 98013.0 + 1341.0)
        self.assertEqual(result["propane_propylene"]["PADD 4"], 3186.0 + 2.0)

    def test_table25_commercial_not_total(self):
        result = parse_psm_table25(PSM25)
        self.assertEqual(result["commercial_crude_stocks"]["US"], 358473.0)
        self.assertEqual(result["refinery_inputs"]["US_daily_average"], 15365.0)
        self.assertEqual(result["field_production"]["US_daily_average"], 5624.0)


if __name__ == "__main__":
    unittest.main()
