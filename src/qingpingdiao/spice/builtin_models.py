"""Curated, ngspice-47-verified Tier 1 SPICE .model and .subckt library."""
from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass


@dataclass(frozen=True)
class BuiltinModelEntry:
    """Single curated Tier 1 SPICE library entry."""

    canonical_name: str
    model_name: str
    part_type: str
    spice_prefix: str
    pin_order: tuple[str, ...]
    card: str
    aliases: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def normalize_part_key(raw: str) -> str:
    """Normalize a part/value string for case- and punctuation-insensitive lookup."""
    return re.sub(r"[^A-Z0-9]", "", raw.strip().upper())


def _card(body: str) -> str:
    return textwrap.dedent(body).strip()


# ---------------------------------------------------------------------------
# Curated Tier 1 Library (all cards verified against ngspice-47)
# ---------------------------------------------------------------------------

BUILTIN_MODELS: tuple[BuiltinModelEntry, ...] = (
    # ======================== DIODES ========================
    BuiltinModelEntry(
        canonical_name="1N4148",
        model_name="D_1N4148",
        part_type="diode",
        spice_prefix="D",
        pin_order=("A", "K"),
        aliases=("1N4148", "1N4148W", "1N4148WS", "1N4148X", "LL4148", "BAV16"),
        notes=("Small-signal fast switching silicon diode (100V, 200mA).",),
        card=(
            ".model D_1N4148 D("
            "IS=2.52e-9 RS=0.568 N=1.752 BV=100 IBV=100u "
            "CJO=4p VJ=0.7 M=0.333 TT=5.76n)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="1N5819",
        model_name="D_1N5819",
        part_type="diode",
        spice_prefix="D",
        pin_order=("A", "K"),
        aliases=("1N5819", "1N5819HW", "1N5819WS", "B5819W", "MBR0540"),
        notes=("Schottky barrier rectifier diode (40V, 1A, low Vf).",),
        card=(
            ".model D_1N5819 D("
            "IS=3.17e-5 RS=0.055 N=1.08 BV=40 IBV=1m "
            "CJO=110p VJ=0.35 M=0.45 EG=0.69 XTI=2)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="SS14",
        model_name="D_SS14",
        part_type="diode",
        spice_prefix="D",
        pin_order=("A", "K"),
        aliases=("SS14", "SS14L", "SK14", "B140"),
        notes=("SMD Schottky barrier rectifier diode (40V, 1A, SMA package).",),
        card=(
            ".model D_SS14 D("
            "IS=2.8e-5 RS=0.065 N=1.10 BV=40 IBV=500u "
            "CJO=110p VJ=0.4 M=0.45 EG=0.69 XTI=2)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="BZX84C3V3",
        model_name="D_BZX84C3V3",
        part_type="diode",
        spice_prefix="D",
        pin_order=("A", "K"),
        aliases=("BZX84C3V3", "BZX84-C3V3", "BZX84C3V3LT1G", "MMBZ5226B", "ZENER3V3"),
        notes=("3.3V 250mW Zener voltage regulator diode.",),
        card=(
            ".model D_BZX84C3V3 D("
            "IS=1e-14 RS=6.0 N=1.05 BV=3.3 IBV=5m "
            "CJO=180p VJ=0.75 M=0.33)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="LED_RED",
        model_name="D_LED_RED",
        part_type="diode",
        spice_prefix="D",
        pin_order=("A", "K"),
        aliases=("LED_RED", "LED-RED", "RED_LED", "LED_R", "LED"),
        notes=("Standard red indicator LED (Vf ~1.9V at 15mA).",),
        card=(
            ".model D_LED_RED D("
            "IS=1.2e-19 RS=4.5 N=1.85 BV=5.0 IBV=10u "
            "CJO=20p VJ=1.6 M=0.33 EG=1.9)"
        ),
    ),
    # ======================== MOSFETS ========================
    BuiltinModelEntry(
        canonical_name="2N7002",
        model_name="X_2N7002",
        part_type="mosfet",
        spice_prefix="X",
        pin_order=("D", "G", "S"),
        aliases=("2N7002", "2N7002K", "2N7002LT1G", "2N7002W", "2N7000"),
        notes=("60V 300mA N-channel small-signal MOSFET (Vgs_th ~2.1V, Rds_on ~2 ohm).",),
        card=_card(
            """
            .subckt X_2N7002 D G S
            Rg G Gi 10
            Rgs Gi S 1e10
            M1 Di Gi S S M_2N7002_INT
            Rd D Di 0.8
            Dbody S D D_2N7002_BD
            .model M_2N7002_INT NMOS(LEVEL=1 VTO=2.1 KP=0.35 LAMBDA=0.02 CGSO=20p CGDO=5p CBD=15p)
            .model D_2N7002_BD D(IS=1e-12 RS=0.8 N=1.1 BV=60 IBV=100u CJO=15p)
            .ends X_2N7002
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="AO3400",
        model_name="X_AO3400",
        part_type="mosfet",
        spice_prefix="X",
        pin_order=("D", "G", "S"),
        aliases=("AO3400", "AO3400A", "SI2302", "SI2302DS"),
        notes=("30V 5.7A logic-level N-channel MOSFET (Vgs_th ~1.05V, Rds_on ~28 mohm).",),
        card=_card(
            """
            .subckt X_AO3400 D G S
            Rg G Gi 2.5
            Rgs Gi S 1e10
            M1 Di Gi S S M_AO3400_INT
            Rd D Di 0.015
            Dbody S D D_AO3400_BD
            .model M_AO3400_INT NMOS(LEVEL=1 VTO=1.05 KP=22.0 LAMBDA=0.015 CGSO=420p CGDO=85p CBD=110p)
            .model D_AO3400_BD D(IS=5e-11 RS=0.04 N=1.08 BV=30 IBV=250u CJO=110p)
            .ends X_AO3400
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="AO3401",
        model_name="X_AO3401",
        part_type="mosfet",
        spice_prefix="X",
        pin_order=("D", "G", "S"),
        aliases=("AO3401", "AO3401A", "SI2301", "SI2301DS"),
        notes=("-30V -4A logic-level P-channel MOSFET (Vgs_th ~-1.0V, Rds_on ~50 mohm).",),
        card=_card(
            """
            .subckt X_AO3401 D G S
            Rg G Gi 3.0
            Rgs Gi S 1e10
            M1 Di Gi S S M_AO3401_INT
            Rd D Di 0.025
            Dbody D S D_AO3401_BD
            .model M_AO3401_INT PMOS(LEVEL=1 VTO=-1.0 KP=12.0 LAMBDA=0.02 CGSO=480p CGDO=95p CBD=120p)
            .model D_AO3401_BD D(IS=5e-11 RS=0.05 N=1.08 BV=30 IBV=250u CJO=120p)
            .ends X_AO3401
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="IRLZ44N",
        model_name="X_IRLZ44N",
        part_type="mosfet",
        spice_prefix="X",
        pin_order=("D", "G", "S"),
        aliases=("IRLZ44N", "IRLZ44NPBF", "IRLZ44"),
        notes=("55V 47A logic-level N-channel power MOSFET (Vgs_th ~1.6V, Rds_on ~22 mohm).",),
        card=_card(
            """
            .subckt X_IRLZ44N D G S
            Rg G Gi 2.0
            Rgs Gi S 1e10
            M1 Di Gi S S M_IRLZ44N_INT
            Rd D Di 0.012
            Dbody S D D_IRLZ44N_BD
            .model M_IRLZ44N_INT NMOS(LEVEL=1 VTO=1.6 KP=35.0 LAMBDA=0.01 CGSO=1200p CGDO=260p CBD=400p)
            .model D_IRLZ44N_BD D(IS=2e-10 RS=0.02 N=1.08 BV=55 IBV=500u CJO=400p)
            .ends X_IRLZ44N
            """
        ),
    ),
    # ======================== BJTS ========================
    BuiltinModelEntry(
        canonical_name="2N2222",
        model_name="Q_2N2222",
        part_type="bjt",
        spice_prefix="Q",
        pin_order=("C", "B", "E"),
        aliases=("2N2222", "2N2222A", "PN2222", "PN2222A", "MMBT2222", "MMBT2222A"),
        notes=("40V 600mA general-purpose NPN BJT (hFE ~200).",),
        card=(
            ".model Q_2N2222 NPN("
            "IS=1.434e-14 BF=200 NF=1.0 VAF=74.03 IKF=0.2847 ISE=1.434e-14 NE=1.307 "
            "BR=6.092 NR=1.0 VAR=24 IKR=0.1 RB=10 RC=1 RE=0.2 "
            "CJE=22.01p CJC=7.306p TF=411.1p TR=46.91n)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="2N3904",
        model_name="Q_2N3904",
        part_type="bjt",
        spice_prefix="Q",
        pin_order=("C", "B", "E"),
        aliases=("2N3904", "MMBT3904", "MMBT3904LT1G", "PZT3904"),
        notes=("40V 200mA general-purpose NPN BJT (hFE ~250).",),
        card=(
            ".model Q_2N3904 NPN("
            "IS=6.734e-15 BF=250 NF=1.0 VAF=74.03 IKF=0.06678 ISE=6.734e-15 NE=1.259 "
            "BR=0.7371 NR=1.0 RB=10 RC=1 RE=0.3 "
            "CJE=4.493p CJC=3.638p TF=301.2p TR=239.5n)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="S8050",
        model_name="Q_S8050",
        part_type="bjt",
        spice_prefix="Q",
        pin_order=("C", "B", "E"),
        aliases=("S8050", "SS8050", "S8050D", "J3Y"),
        notes=("25V 500mA NPN BJT (hFE ~200).",),
        card=(
            ".model Q_S8050 NPN("
            "IS=2.5e-14 BF=200 NF=1.0 VAF=60 IKF=0.5 ISE=2e-14 NE=1.3 "
            "BR=5.0 RB=8 RC=0.5 RE=0.2 CJE=25p CJC=10p TF=500p TR=50n)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="S8550",
        model_name="Q_S8550",
        part_type="bjt",
        spice_prefix="Q",
        pin_order=("C", "B", "E"),
        aliases=("S8550", "SS8550", "S8550D", "2TY"),
        notes=("-25V -500mA PNP BJT (hFE ~200).",),
        card=(
            ".model Q_S8550 PNP("
            "IS=2.5e-14 BF=200 NF=1.0 VAF=55 IKF=0.5 ISE=2e-14 NE=1.3 "
            "BR=5.0 RB=8 RC=0.5 RE=0.2 CJE=28p CJC=12p TF=550p TR=55n)"
        ),
    ),
    # ======================== OP-AMPS ========================
    BuiltinModelEntry(
        canonical_name="LM358",
        model_name="X_LM358",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("IN+", "IN-", "VCC", "VEE", "OUT"),
        aliases=("LM358", "LM358N", "LM358DR", "LM358DT", "LM358P", "LM358A", "LM258"),
        notes=(
            (
                "Dual general-purpose op-amp behavioral macro "
                "(GBW=1MHz, Aol=100dB, Voh=VCC-1.5V, Vol=VEE+0.05V)."
            ),
        ),
        card=_card(
            """
            .subckt X_LM358 inp inn vcc vee out
            Rin inp inn 2e6
            Ricmp inp vee 1e9
            Ricmn inn vee 1e9
            Rq vcc vee 10k
            * Single-pole gain stage: Aol=1e5 (100dB), f_p=10Hz => GBW=1MHz
            G1 0 n_gain inp inn 1e-1
            Rpole n_gain 0 1e6
            Cpole n_gain 0 15.915n
            * Smooth rail-clamped output stage (Voh=VCC-1.5V, Vol=VEE+0.05V)
            B_out n_drv 0 V = 0.5*((V(vcc)-1.5)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-1.5)-(V(vee)+0.05))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-1.5)-(V(vee)+0.05))))
            Rout n_drv out 50
            .ends X_LM358
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="TL072",
        model_name="X_TL072",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("IN+", "IN-", "VCC", "VEE", "OUT"),
        aliases=("TL072", "TL072CP", "TL072CDR", "TL072IDT", "TL071", "TL074"),
        notes=(
            (
                "JFET-input low-noise op-amp behavioral macro "
                "(GBW=3MHz, Aol=106dB, high Rin=1e12 ohm)."
            ),
        ),
        card=_card(
            """
            .subckt X_TL072 inp inn vcc vee out
            Rin inp inn 1e12
            Ricmp inp vee 1e12
            Ricmn inn vee 1e12
            Rq vcc vee 8k
            * Single-pole gain stage: Aol=2e5 (106dB), f_p=15Hz => GBW=3MHz
            G1 0 n_gain inp inn 2e-1
            Rpole n_gain 0 1e6
            Cpole n_gain 0 10.61n
            * Smooth rail-clamped output stage (Voh=VCC-1.5V, Vol=VEE+1.5V)
            B_out n_drv 0 V = 0.5*((V(vcc)-1.5)+(V(vee)+1.5)) + 0.5*max(0.1, (V(vcc)-1.5)-(V(vee)+1.5))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-1.5)-(V(vee)+1.5))))
            Rout n_drv out 40
            .ends X_TL072
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="OPA2376",
        model_name="X_OPA2376",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("IN+", "IN-", "VCC", "VEE", "OUT"),
        aliases=("OPA2376", "OPA2376AIDR", "OPA2376AIDGKR"),
        notes=(
            (
                "Precision CMOS rail-to-rail op-amp behavioral macro "
                "(GBW=5.5MHz, Aol=120dB, rail-to-rail output)."
            ),
        ),
        card=_card(
            """
            .subckt X_OPA2376 inp inn vcc vee out
            Rin inp inn 1e12
            Ricmp inp vee 1e12
            Ricmn inn vee 1e12
            Rq vcc vee 6k
            * Single-pole gain stage: Aol=1e6 (120dB), f_p=5.5Hz => GBW=5.5MHz
            G1 0 n_gain inp inn 1.0
            Rpole n_gain 0 1e6
            Cpole n_gain 0 28.94n
            * Smooth rail-to-rail output stage (50mV headroom)
            B_out n_drv 0 V = 0.5*((V(vcc)-0.05)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.05)-(V(vee)+0.05))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-0.05)-(V(vee)+0.05))))
            Rout n_drv out 25
            .ends X_OPA2376
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="LMV358",
        model_name="X_LMV358",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("IN+", "IN-", "VCC", "VEE", "OUT"),
        aliases=("LMV358", "LMV358IDR", "LMV358MM", "LMV324"),
        notes=(
            (
                "Low-voltage rail-to-rail output op-amp behavioral macro "
                "(GBW=1MHz, Aol=100dB, Voh=VCC-0.1V, Vol=VEE+0.05V)."
            ),
        ),
        card=_card(
            """
            .subckt X_LMV358 inp inn vcc vee out
            Rin inp inn 1e9
            Ricmp inp vee 1e9
            Ricmn inn vee 1e9
            Rq vcc vee 25k
            * Single-pole gain stage: Aol=1e5 (100dB), f_p=10Hz => GBW=1MHz
            G1 0 n_gain inp inn 1e-1
            Rpole n_gain 0 1e6
            Cpole n_gain 0 15.915n
            * Smooth rail-to-rail output stage
            B_out n_drv 0 V = 0.5*((V(vcc)-0.1)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.1)-(V(vee)+0.05))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-0.1)-(V(vee)+0.05))))
            Rout n_drv out 45
            .ends X_LMV358
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="OPAMP_5PIN",
        model_name="X_OPAMP_5PIN",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("1", "2", "3", "4", "5"),
        aliases=(
            "OPAMP_5PIN",
            "OPA197",
            "OPA197IDBVR",
            "OPA197IDBVT",
            "OPA333",
            "OPA333AIDBVR",
            "OPA376",
            "OPA376AIDBVR",
            "TLV9001",
            "TLV9001IDBVR",
            "SGM8551",
            "SGM8551XN5G",
            "GS8551",
            "GS8551-TR",
            "GS8551-CR",
            "TP1541",
            "TP1541-TR",
            "TP1541-CR",
            "RS8551",
            "TP5551",
            "MCP6001",
            "MCP6001T",
        ),
        notes=(
            (
                "5-pin SOT-23-5 single rail-to-rail op-amp macro "
                "(standard pinout 1=OUT, 2=V-, 3=IN+, 4=IN-, 5=V+; GBW=10MHz, Aol=120dB)."
            ),
        ),
        card=_card(
            """
            .subckt X_OPAMP_5PIN out vee inp inn vcc
            Rin inp inn 1e12
            Ricmp inp vee 1e12
            Ricmn inn vee 1e12
            Rq vcc vee 8k
            * Single-pole gain stage: Aol=1e6 (120dB), f_p=10Hz => GBW=10MHz
            G1 0 n_gain inp inn 1.0
            Rpole n_gain 0 1e6
            Cpole n_gain 0 15.915n
            * Smooth rail-to-rail output stage (50mV headroom)
            B_out n_drv 0 V = 0.5*((V(vcc)-0.05)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.05)-(V(vee)+0.05))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-0.05)-(V(vee)+0.05))))
            Rout n_drv out 30
            .ends X_OPAMP_5PIN
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="LMV321",
        model_name="X_LMV321_5PIN",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("1", "2", "3", "4", "5"),
        aliases=(
            "LMV321",
            "LMV321IDBVR",
            "LMV321IDBVT",
            "LMV321IDBVR_C7972",
            "LMV321M5",
            "LMV321SQ",
            "SGM321",
            "SGM321XN5G",
            "SGM321XN5G/TR",
            "SGM321YN5G",
            "SGM321YN5G/TR",
        ),
        notes=(
            (
                "5-pin SOT-23-5 LMV321 single rail-to-rail op-amp macro "
                "(TI DBV pinout 1=IN+, 2=V-, 3=IN-, 4=OUT, 5=V+; GBW=1MHz, Aol=100dB)."
            ),
        ),
        card=_card(
            """
            .subckt X_LMV321_5PIN inp vee inn out vcc
            Rin inp inn 1e9
            Ricmp inp vee 1e9
            Ricmn inn vee 1e9
            Rq vcc vee 25k
            * Single-pole gain stage: Aol=1e5 (100dB), f_p=10Hz => GBW=1MHz
            G1 0 n_gain inp inn 1e-1
            Rpole n_gain 0 1e6
            Cpole n_gain 0 15.915n
            * Smooth rail-to-rail output stage (Voh=VCC-0.1V, Vol=VEE+0.05V)
            B_out n_drv 0 V = 0.5*((V(vcc)-0.1)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.1)-(V(vee)+0.05))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-0.1)-(V(vee)+0.05))))
            Rout n_drv out 45
            .ends X_LMV321_5PIN
            """
        ),
    ),
    # ======================== LDOS ========================
    BuiltinModelEntry(
        canonical_name="AMS1117-3.3",
        model_name="X_AMS1117_3V3",
        part_type="ldo",
        spice_prefix="X",
        pin_order=("IN", "GND", "OUT"),
        aliases=(
            "AMS1117-3.3",
            "AMS1117_3.3",
            "AMS1117-3V3",
            "AMS111733",
            "LM1117-3.3",
            "LM1117IMPX-3.3",
            "LD1117S33TR",
        ),
        notes=("3.3V 1A LDO behavioral macro (Vdrop=1.1V, Iq~5mA, Rout=0.05 ohm).",),
        card=_card(
            """
            .subckt X_AMS1117_3V3 vin gnd vout
            Riq vin gnd 1k
            * Smooth dropout-limited voltage regulation (Vref=3.3V, Vdrop=1.1V)
            B_vreg n_reg gnd V = 0.5*(0.5*((V(vin,gnd)-1.1)+3.3 - sqrt(((V(vin,gnd)-1.1)-3.3)^2 + 1e-4)) + sqrt((0.5*((V(vin,gnd)-1.1)+3.3 - sqrt(((V(vin,gnd)-1.1)-3.3)^2 + 1e-4)))^2 + 1e-6))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.05
            B_iin vin gnd I = max(0, I(Vsense))
            .ends X_AMS1117_3V3
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="ME6211C33",
        model_name="X_ME6211C33",
        part_type="ldo",
        spice_prefix="X",
        pin_order=("IN", "GND", "OUT"),
        aliases=(
            "ME6211",
            "ME6211C33",
            "ME6211C33M5G",
            "ME6211C33M5G-N",
            "ME6211C33M5G_C82942",
            "ME6211C33PG",
            "ME6211A33",
            "ME6211A33M5G",
            "ME6211-3.3",
        ),
        notes=("3.3V 500mA ultra-low-Iq LDO behavioral macro (Vdrop=0.12V, Iq~40uA).",),
        card=_card(
            """
            .subckt X_ME6211C33 vin gnd vout
            Riq vin gnd 100k
            * Smooth dropout-limited voltage regulation (Vref=3.3V, Vdrop=0.12V)
            B_vreg n_reg gnd V = 0.5*(0.5*((V(vin,gnd)-0.12)+3.3 - sqrt(((V(vin,gnd)-0.12)-3.3)^2 + 1e-4)) + sqrt((0.5*((V(vin,gnd)-0.12)+3.3 - sqrt(((V(vin,gnd)-0.12)-3.3)^2 + 1e-4)))^2 + 1e-6))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.08
            B_iin vin gnd I = max(0, I(Vsense))
            .ends X_ME6211C33
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="LM7805",
        model_name="X_LM7805",
        part_type="ldo",
        spice_prefix="X",
        pin_order=("IN", "GND", "OUT"),
        aliases=("LM7805", "L7805", "L7805CV", "L7805ABV", "7805", "MC7805"),
        notes=("5.0V 1A linear regulator behavioral macro (Vdrop=2.0V, Iq~5mA).",),
        card=_card(
            """
            .subckt X_LM7805 vin gnd vout
            Riq vin gnd 1.5k
            * Smooth dropout-limited voltage regulation (Vref=5.0V, Vdrop=2.0V)
            B_vreg n_reg gnd V = 0.5*(0.5*((V(vin,gnd)-2.0)+5.0 - sqrt(((V(vin,gnd)-2.0)-5.0)^2 + 1e-4)) + sqrt((0.5*((V(vin,gnd)-2.0)+5.0 - sqrt(((V(vin,gnd)-2.0)-5.0)^2 + 1e-4)))^2 + 1e-6))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.04
            B_iin vin gnd I = max(0, I(Vsense))
            .ends X_LM7805
            """
        ),
    ),
    # ======================== BUCK CONVERTERS ========================
    BuiltinModelEntry(
        canonical_name="TPS5430",
        model_name="X_TPS5430",
        part_type="buck",
        spice_prefix="X",
        pin_order=("VIN", "GND", "VOUT", "FB"),
        aliases=("TPS5430", "TPS5430DDA", "TPS5430DDAR", "TPS54302"),
        notes=(
            (
                "5.5V-36V 3A averaged behavioral Buck converter macro "
                "(Vref=1.221V, eff=90%, max_duty=0.89)."
            ),
        ),
        card=_card(
            """
            .subckt X_TPS5430 vin gnd vout fb
            Rfb_in fb gnd 1e7
            Riq vin gnd 10k
            * Averaged error amplifier regulating V(fb,gnd) -> 1.221V
            B_err n_err gnd V = 1000*(1.221 - V(fb,gnd))
            Rcomp n_err n_ctrl 1k
            Ccomp n_ctrl gnd 10n
            * Smoothly bounded output voltage in [0, 0.89*V(vin,gnd)]
            B_vout n_reg gnd V = 0.5*max(0.05, 0.89*max(0, V(vin,gnd)))*(1 + tanh((V(n_ctrl,gnd) - 0.5*max(0.05, 0.89*max(0, V(vin,gnd))))/max(0.05, 0.5*0.89*max(0, V(vin,gnd)))))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.05
            * Power-balanced input current draw (efficiency = 0.90)
            B_iin vin gnd I = max(0, I(Vsense)*max(0, V(vout,gnd))/(0.90*max(1.0, V(vin,gnd))))
            .ends X_TPS5430
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="LM2596",
        model_name="X_LM2596",
        part_type="buck",
        spice_prefix="X",
        pin_order=("VIN", "GND", "VOUT", "FB"),
        aliases=("LM2596", "LM2596S", "LM2596S-ADJ", "LM2596T", "LM2596T-ADJ"),
        notes=(
            (
                "4.5V-40V 3A averaged/steady-state behavioral Buck converter macro "
                "(Vref=1.23V, eff=85%, max_duty=0.90; for DC loop & PDN drop analysis, "
                "without high-frequency switching ripple)."
            ),
        ),
        card=_card(
            """
            .subckt X_LM2596 vin gnd vout fb
            Rfb_in fb gnd 1e7
            Riq vin gnd 8k
            * Averaged error amplifier regulating V(fb,gnd) -> 1.23V
            B_err n_err gnd V = 1000*(1.23 - V(fb,gnd))
            Rcomp n_err n_ctrl 1k
            Ccomp n_ctrl gnd 10n
            * Smoothly bounded output voltage in [0, 0.90*V(vin,gnd)]
            B_vout n_reg gnd V = 0.5*max(0.05, 0.90*max(0, V(vin,gnd)))*(1 + tanh((V(n_ctrl,gnd) - 0.5*max(0.05, 0.90*max(0, V(vin,gnd))))/max(0.05, 0.5*0.90*max(0, V(vin,gnd)))))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.06
            * Power-balanced input current draw (efficiency = 0.85)
            B_iin vin gnd I = max(0, I(Vsense)*max(0, V(vout,gnd))/(0.85*max(1.0, V(vin,gnd))))
            .ends X_LM2596
            """
        ),
    ),
    # ======================== v0.4 INDUSTRIAL PRO MODELS ========================
    BuiltinModelEntry(
        canonical_name="SS34",
        model_name="D_SS34",
        part_type="diode",
        spice_prefix="D",
        pin_order=("A", "K"),
        aliases=("SS34", "SS34L", "SK34", "B340", "B340A", "MBRS340"),
        notes=("40V 3A power Schottky barrier rectifier diode (SMC/SMA, low Vf ~0.42V).",),
        card=(
            ".model D_SS34 D("
            "IS=8.5e-5 RS=0.028 N=1.08 BV=40 IBV=1m "
            "CJO=260p VJ=0.38 M=0.45 EG=0.69 XTI=2)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="SMBJ5.0A",
        model_name="D_SMBJ5V0A",
        part_type="diode",
        spice_prefix="D",
        pin_order=("A", "K"),
        aliases=("SMBJ5.0A", "SMBJ5V0A", "SMB_TVS_5V", "SMAJ5.0A", "PESD5V0", "TVS5V"),
        notes=("5.0V standoff 600W unidirectional TVS/ESD protection diode (Vbr ~6.4V).",),
        card=(
            ".model D_SMBJ5V0A D("
            "IS=2e-12 RS=0.35 N=1.15 BV=6.4 IBV=1m "
            "CJO=450p VJ=0.75 M=0.33)"
        ),
    ),
    BuiltinModelEntry(
        canonical_name="OP07",
        model_name="X_OP07",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("IN+", "IN-", "VCC", "VEE", "OUT"),
        aliases=("OP07", "OP07C", "OP07CP", "OP07CS", "OP07D", "OP07DR", "OP27", "AD8628"),
        notes=(
            (
                "Ultralow-offset precision op-amp macro "
                "(Aol ~126dB, GBW ~600kHz, high CMRR, smooth rail clamp)."
            ),
        ),
        card=_card(
            """
            .subckt X_OP07 inp inn vcc vee out
            Rin inp inn 30Meg
            Rcm_p inp vee 500Meg
            Rcm_n inn vee 500Meg
            Riq vcc vee 20k
            * Single-pole gain stage: gm=2mS, R1=1G => Aol=2e6 (126dB), C1=530p => GBW~600kHz
            G1 0 n_gain inp inn 2m
            R1 n_gain 0 1G
            C1 n_gain 0 530p
            B_mid n_mid 0 V = 0.5*(V(vcc) + V(vee))
            B_half n_half 0 V = max(0.05, 0.5*(V(vcc) - V(vee)) - 1.2)
            B_clamp n_int 0 V = V(n_mid) + V(n_half)*tanh((V(n_gain) - V(n_mid))/V(n_half))
            Rout n_int out 60
            .ends X_OP07
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="NE555",
        model_name="X_NE555",
        part_type="timer",
        spice_prefix="X",
        pin_order=("1", "2", "3", "4", "5", "6", "7", "8"),
        aliases=("NE555", "NE555P", "NE555DR", "LM555", "TLC555", "SE555", "SA555"),
        notes=(
            (
                "Industry-standard 555 timer behavioral macro "
                "(1:GND 2:TRIG 3:OUT 4:RESET 5:CTRL 6:THRES 7:DISCH 8:VCC, smooth hysteretic stage)."
            ),
        ),
        card=_card(
            """
            .subckt X_NE555 gnd trig out reset ctrl thres disch vcc
            * Internal 5k-5k-5k reference divider (V(ctrl)=2/3 VCC, V(n_lo)=1/3 VCC)
            Rdiv1 vcc ctrl 5k
            Rdiv2 ctrl n_lo 5k
            Rdiv3 n_lo gnd 5k
            Rtrig trig gnd 10Meg
            Rthres thres gnd 10Meg
            Rrst reset vcc 100k
            * Smooth positive-feedback hysteretic latch driven by TRIG vs n_lo, THRES vs CTRL, and active-low RESET
            B_drv n_drv gnd V = 1.0*tanh(6*V(n_q,gnd)) + 0.85*(1 + tanh(40*(V(n_lo,gnd) - V(trig,gnd)))) - 0.85*(1 + tanh(40*(V(thres,gnd) - V(ctrl,gnd)))) - 0.85*(1 + tanh(20*(0.7 - V(reset,gnd))))
            Rlat n_drv n_q 1k
            Clat n_q gnd 5n
            * Output buffer gated by active-low RESET
            B_out n_out_int gnd V = max(0, V(vcc,gnd) - 1.2) * 0.5*(1 + tanh(12*V(n_q,gnd))) * 0.5*(1 + tanh(10*(V(reset,gnd) - 0.7)))
            Rout n_out_int out 35
            * Open-collector discharge transistor (conducts when OUT is low; conductance form keeps R_dis ~15 ohm until latch snaps)
            B_dis disch gnd I = V(disch,gnd) * (1e-6 + 0.0667 * 0.5*(1 - tanh(20*V(n_q,gnd))))
            .ends X_NE555
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="TP4056",
        model_name="X_TP4056",
        part_type="charger",
        spice_prefix="X",
        pin_order=("1", "2", "3", "4", "5", "6", "7", "8", "9"),
        aliases=("TP4056", "TP4056E", "TC4056", "TC4056A", "LP4056", "BL4056"),
        notes=(
            (
                "1A standalone linear Li-Ion battery charger steady-state behavioral macro "
                "(regulates BAT to 4.2V from 5V VBUS for DC loop & PDN drop analysis, "
                "without transient CC/CV charge curve or thermal foldback)."
            ),
        ),
        card=_card(
            """
            .subckt X_TP4056 temp prog gnd vcc bat stdby chrg ce ep
            Rtemp temp gnd 100k
            Rprog prog gnd 10k
            Rce ce vcc 100k
            Rep ep gnd 0.1
            Rstdby stdby vcc 100k
            Rchrg chrg gnd 50
            Riq vcc gnd 5k
            B_bat n_bat gnd V = min(4.2, max(0, V(vcc,gnd) - 0.35)) * 0.5*(1 + tanh(8*(V(ce,gnd) - 0.8)))
            Rbat n_bat bat 0.25
            .ends X_TP4056
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="NE5532",
        model_name="X_NE5532_DUAL",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("1", "2", "3", "4", "5", "6", "7", "8"),
        aliases=(
            "NE5532",
            "NE5532DR",
            "NE5532P",
            "NE5532N",
            "TL082",
            "TL082CDR",
            "TL082CP",
            "OPA2134",
            "HGV8552",
        ),
        notes=(
            (
                "8-pin dual low-noise audio op-amp macro (pin order 1=OUT1, 2=IN1-, 3=IN1+, "
                "4=VEE, 5=IN2+, 6=IN2-, 7=OUT2, 8=VCC; GBW=10MHz, Aol=100dB)."
            ),
        ),
        card=_card(
            """
            .subckt X_NE5532_DUAL out1 inn1 inp1 vee inp2 inn2 out2 vcc
            * Supply quiescent draw
            Rq vcc vee 4k
            * Channel 1 (Aol=1e5, fp=100Hz => GBW=10MHz)
            Rin1 inp1 inn1 300k
            Ricm1p inp1 vee 1e8
            Ricm1n inn1 vee 1e8
            G1 0 ng1 inp1 inn1 1e-1
            Rp1 ng1 0 1e6
            Cp1 ng1 0 1.5915n
            B_o1 nd1 0 V = 0.5*((V(vcc)-1.2)+(V(vee)+1.2)) + 0.5*max(0.2, (V(vcc)-1.2)-(V(vee)+1.2))*tanh(V(ng1)/max(0.1, 0.5*((V(vcc)-1.2)-(V(vee)+1.2))))
            Ro1 nd1 out1 30
            * Channel 2 (Aol=1e5, fp=100Hz => GBW=10MHz)
            Rin2 inp2 inn2 300k
            Ricm2p inp2 vee 1e8
            Ricm2n inn2 vee 1e8
            G2 0 ng2 inp2 inn2 1e-1
            Rp2 ng2 0 1e6
            Cp2 ng2 0 1.5915n
            B_o2 nd2 0 V = 0.5*((V(vcc)-1.2)+(V(vee)+1.2)) + 0.5*max(0.2, (V(vcc)-1.2)-(V(vee)+1.2))*tanh(V(ng2)/max(0.1, 0.5*((V(vcc)-1.2)-(V(vee)+1.2))))
            Ro2 nd2 out2 30
            .ends X_NE5532_DUAL
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="RS624",
        model_name="X_QUAD_OPAMP14",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14"),
        aliases=(
            "RS624",
            "RS624XQ",
            "RS724",
            "RS724XQ",
            "TLV2374",
            "TLV2374IPWR",
            "LM324",
            "LM324DR",
        ),
        notes=(
            (
                "14-pin quad rail-to-rail op-amp macro (1=OUTA, 2=INA-, 3=INA+, 4=VCC, "
                "5=INB+, 6=INB-, 7=OUTB, 8=OUTC, 9=INC-, 10=INC+, 11=VEE, 12=IND+, 13=IND-, 14=OUTD; GBW=7MHz)."
            ),
        ),
        card=_card(
            """
            .subckt X_QUAD_OPAMP14 out1 inn1 inp1 vcc inp2 inn2 out2 out3 inn3 inp3 vee inp4 inn4 out4
            Rq vcc vee 6k
            * Ch A
            Rin1 inp1 inn1 1e9
            G1 0 ng1 inp1 inn1 1e-1
            Rp1 ng1 0 1e6
            Cp1 ng1 0 2.273n
            B_o1 nd1 0 V = 0.5*((V(vcc)-0.05)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.05)-(V(vee)+0.05))*tanh(V(ng1)/max(0.05, 0.5*((V(vcc)-0.05)-(V(vee)+0.05))))
            Ro1 nd1 out1 40
            * Ch B
            Rin2 inp2 inn2 1e9
            G2 0 ng2 inp2 inn2 1e-1
            Rp2 ng2 0 1e6
            Cp2 ng2 0 2.273n
            B_o2 nd2 0 V = 0.5*((V(vcc)-0.05)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.05)-(V(vee)+0.05))*tanh(V(ng2)/max(0.05, 0.5*((V(vcc)-0.05)-(V(vee)+0.05))))
            Ro2 nd2 out2 40
            * Ch C
            Rin3 inp3 inn3 1e9
            G3 0 ng3 inp3 inn3 1e-1
            Rp3 ng3 0 1e6
            Cp3 ng3 0 2.273n
            B_o3 nd3 0 V = 0.5*((V(vcc)-0.05)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.05)-(V(vee)+0.05))*tanh(V(ng3)/max(0.05, 0.5*((V(vcc)-0.05)-(V(vee)+0.05))))
            Ro3 nd3 out3 40
            * Ch D
            Rin4 inp4 inn4 1e9
            G4 0 ng4 inp4 inn4 1e-1
            Rp4 ng4 0 1e6
            Cp4 ng4 0 2.273n
            B_o4 nd4 0 V = 0.5*((V(vcc)-0.05)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.05)-(V(vee)+0.05))*tanh(V(ng4)/max(0.05, 0.5*((V(vcc)-0.05)-(V(vee)+0.05))))
            Ro4 nd4 out4 40
            .ends X_QUAD_OPAMP14
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="CJ78M05",
        model_name="X_78M05",
        part_type="ldo",
        spice_prefix="X",
        pin_order=("1", "2", "3"),
        aliases=("CJ78M05", "CJ78M05_C9070", "78M05", "LM78M05", "L7805", "LM7805"),
        notes=("5.0V 500mA fixed linear regulator behavioral macro (pin 1=IN, 2=GND, 3=OUT).",),
        card=_card(
            """
            .subckt X_78M05 vin gnd vout
            Riq vin gnd 1.2k
            B_reg n_reg gnd V = min(5.0, max(0, V(vin,gnd) - 1.5))
            Rout n_reg vout 0.15
            .ends X_78M05
            """
        ),
    ),
    # ======================== DOMESTIC IC TIER-1 MODELS ========================
    # ---- Domestic LDOs ----
    BuiltinModelEntry(
        canonical_name="RT9013-33",
        model_name="X_RT9013_3V3",
        part_type="ldo",
        spice_prefix="X",
        pin_order=("IN", "GND", "OUT"),
        aliases=(
            "RT9013",
            "RT9013-33",
            "RT9013-33GB",
            "RT9013-33PB",
            "RT9013-33GQW",
            "RT9013_33",
            "RT901333GB",
        ),
        notes=(
            (
                "Richtek 3.3V 500mA low-dropout LDO averaged behavioral macro for DC/AC/startup "
                "convergence (Vdrop=0.25V, Iq~25uA, Rout=0.06 ohm; excludes switching ripple, "
                "current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_RT9013_3V3 vin gnd vout
            Riq vin gnd 132k
            * Smooth dropout-limited voltage regulation (Vref=3.3V, Vdrop=0.25V)
            B_vreg n_reg gnd V = 0.5*(0.5*((V(vin,gnd)-0.25)+3.3 - sqrt(((V(vin,gnd)-0.25)-3.3)^2 + 1e-4)) + sqrt((0.5*((V(vin,gnd)-0.25)+3.3 - sqrt(((V(vin,gnd)-0.25)-3.3)^2 + 1e-4)))^2 + 1e-6))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.06
            B_iin vin gnd I = max(0, I(Vsense))
            .ends X_RT9013_3V3
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="SGM2019-3.3",
        model_name="X_SGM2019_3V3",
        part_type="ldo",
        spice_prefix="X",
        pin_order=("IN", "GND", "OUT"),
        aliases=(
            "SGM2019",
            "SGM2019-3.3",
            "SGM2019-3.3YN5G",
            "SGM2019-3.3YN5G/TR",
            "SGM2019-3.3XN5G",
            "SGM2019_3V3",
        ),
        notes=(
            (
                "SG Micro 3.3V 300mA low-noise RF LDO averaged behavioral macro for DC/AC/startup "
                "convergence (Vdrop=0.16V, Iq~180uA, Rout=0.08 ohm; excludes switching ripple, "
                "current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_SGM2019_3V3 vin gnd vout
            Riq vin gnd 20k
            * Smooth dropout-limited voltage regulation (Vref=3.3V, Vdrop=0.16V)
            B_vreg n_reg gnd V = 0.5*(0.5*((V(vin,gnd)-0.16)+3.3 - sqrt(((V(vin,gnd)-0.16)-3.3)^2 + 1e-4)) + sqrt((0.5*((V(vin,gnd)-0.16)+3.3 - sqrt(((V(vin,gnd)-0.16)-3.3)^2 + 1e-4)))^2 + 1e-6))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.08
            B_iin vin gnd I = max(0, I(Vsense))
            .ends X_SGM2019_3V3
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="XC6206P33",
        model_name="X_XC6206P33",
        part_type="ldo",
        spice_prefix="X",
        pin_order=("IN", "GND", "OUT"),
        aliases=(
            "XC6206",
            "XC6206P33",
            "XC6206P332MR",
            "XC6206P332MR-G",
            "XC6206P332MR_C5446",
            "XC6206P332PR",
            "XC6206-3.3",
        ),
        notes=(
            (
                "3.3V 200mA ultra-low-Iq CMOS LDO averaged behavioral macro for DC/AC/startup "
                "convergence (LCSC C5446, Vdrop=0.25V, Iq~1uA, Rout=0.12 ohm; excludes switching "
                "ripple, current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_XC6206P33 vin gnd vout
            Riq vin gnd 3.3Meg
            * Smooth dropout-limited voltage regulation (Vref=3.3V, Vdrop=0.25V)
            B_vreg n_reg gnd V = 0.5*(0.5*((V(vin,gnd)-0.25)+3.3 - sqrt(((V(vin,gnd)-0.25)-3.3)^2 + 1e-4)) + sqrt((0.5*((V(vin,gnd)-0.25)+3.3 - sqrt(((V(vin,gnd)-0.25)-3.3)^2 + 1e-4)))^2 + 1e-6))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.12
            B_iin vin gnd I = max(0, I(Vsense))
            .ends X_XC6206P33
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="HT7333",
        model_name="X_HT7333",
        part_type="ldo",
        spice_prefix="X",
        pin_order=("IN", "GND", "OUT"),
        aliases=(
            "HT7333",
            "HT7333-A",
            "HT7333-1",
            "HT7333-A-1",
            "HT7333A",
            "HT7333-3.3",
        ),
        notes=(
            (
                "Holtek 3.3V 250mA ultra-low-power LDO averaged behavioral macro for DC/AC/startup "
                "convergence (Vdrop=0.12V, Iq~4uA, Rout=0.10 ohm; excludes switching ripple, "
                "current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_HT7333 vin gnd vout
            Riq vin gnd 825k
            * Smooth dropout-limited voltage regulation (Vref=3.3V, Vdrop=0.12V)
            B_vreg n_reg gnd V = 0.5*(0.5*((V(vin,gnd)-0.12)+3.3 - sqrt(((V(vin,gnd)-0.12)-3.3)^2 + 1e-4)) + sqrt((0.5*((V(vin,gnd)-0.12)+3.3 - sqrt(((V(vin,gnd)-0.12)-3.3)^2 + 1e-4)))^2 + 1e-6))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.10
            B_iin vin gnd I = max(0, I(Vsense))
            .ends X_HT7333
            """
        ),
    ),
    # ---- Domestic DC-DC Converters (Buck / Boost) ----
    BuiltinModelEntry(
        canonical_name="SY8089",
        model_name="X_SY8089",
        part_type="buck",
        spice_prefix="X",
        pin_order=("VIN", "GND", "VOUT", "FB"),
        aliases=(
            "SY8089",
            "SY8089A",
            "SY8089AAAC",
            "SY8089A1AAC",
            "SY8089AAC",
        ),
        notes=(
            (
                "Silergy 2.7V-5.5V 1.5MHz 2A averaged behavioral Buck converter macro for "
                "DC/AC/startup convergence (Vref=0.6V, eff=92%, max_duty=0.98; excludes "
                "switching ripple, current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_SY8089 vin gnd vout fb
            Rfb_in fb gnd 1e7
            Riq vin gnd 50k
            * Averaged error amplifier regulating V(fb,gnd) -> 0.6V
            B_err n_err gnd V = 1000*(0.6 - V(fb,gnd))
            Rcomp n_err n_ctrl 1k
            Ccomp n_ctrl gnd 10n
            * Smoothly bounded output voltage in [0, 0.98*V(vin,gnd)]
            B_vout n_reg gnd V = 0.5*max(0.05, 0.98*max(0, V(vin,gnd)))*(1 + tanh((V(n_ctrl,gnd) - 0.5*max(0.05, 0.98*max(0, V(vin,gnd))))/max(0.05, 0.5*0.98*max(0, V(vin,gnd)))))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.04
            * Power-balanced input current draw (efficiency = 0.92)
            B_iin vin gnd I = max(0, I(Vsense)*max(0, V(vout,gnd))/(0.92*max(1.0, V(vin,gnd))))
            .ends X_SY8089
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="SY8113",
        model_name="X_SY8113",
        part_type="buck",
        spice_prefix="X",
        pin_order=("VIN", "GND", "VOUT", "FB"),
        aliases=(
            "SY8113",
            "SY8113B",
            "SY8113BADC",
            "SY8113ADC",
            "SY8113IADC",
        ),
        notes=(
            (
                "Silergy 4.5V-18V 500kHz 3A averaged behavioral Buck converter macro for "
                "DC/AC/startup convergence (Vref=0.6V, eff=92%, max_duty=0.95; excludes "
                "switching ripple, current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_SY8113 vin gnd vout fb
            Rfb_in fb gnd 1e7
            Riq vin gnd 40k
            * Averaged error amplifier regulating V(fb,gnd) -> 0.6V
            B_err n_err gnd V = 1000*(0.6 - V(fb,gnd))
            Rcomp n_err n_ctrl 1k
            Ccomp n_ctrl gnd 10n
            * Smoothly bounded output voltage in [0, 0.95*V(vin,gnd)]
            B_vout n_reg gnd V = 0.5*max(0.05, 0.95*max(0, V(vin,gnd)))*(1 + tanh((V(n_ctrl,gnd) - 0.5*max(0.05, 0.95*max(0, V(vin,gnd))))/max(0.05, 0.5*0.95*max(0, V(vin,gnd)))))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.04
            * Power-balanced input current draw (efficiency = 0.92)
            B_iin vin gnd I = max(0, I(Vsense)*max(0, V(vout,gnd))/(0.92*max(1.0, V(vin,gnd))))
            .ends X_SY8113
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="MT3608",
        model_name="X_MT3608",
        part_type="boost",
        spice_prefix="X",
        pin_order=("VIN", "GND", "VOUT", "FB"),
        aliases=(
            "MT3608",
            "MT3608L",
            "B628",
            "B6286",
        ),
        notes=(
            (
                "AeroSemi 2V-24V 1.2MHz 2A averaged behavioral Boost converter macro for "
                "DC/AC/startup convergence (Vref=0.6V, Vout_max=28V, eff=88%; B628/B6286 are "
                "MT3608 SOT-23-6 silkscreen markings; excludes switching ripple, current-limit "
                "foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_MT3608 vin gnd vout fb
            Rfb_in fb gnd 1e7
            Riq vin gnd 10k
            * Averaged error amplifier regulating V(fb,gnd) -> 0.6V
            B_err n_err gnd V = 1000*(0.6 - V(fb,gnd))
            Rcomp n_err n_ctrl 1k
            Ccomp n_ctrl gnd 10n
            * Smoothly bounded Boost output in [max(0, Vin-0.3), min(28V, 6*Vin)]
            B_vmin n_vmin gnd V = max(0, V(vin,gnd) - 0.3)
            B_vmax n_vmax gnd V = min(28.0, max(V(n_vmin,gnd) + 0.1, 6.0*max(0, V(vin,gnd))))
            B_mid n_mid gnd V = 0.5*(V(n_vmax,gnd) + V(n_vmin,gnd))
            B_half n_half gnd V = max(0.05, 0.5*(V(n_vmax,gnd) - V(n_vmin,gnd)))
            B_vout n_reg gnd V = V(n_mid,gnd) + V(n_half,gnd)*tanh((V(n_ctrl,gnd) - V(n_mid,gnd))/V(n_half,gnd))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.08
            * Power-balanced input current draw (efficiency = 0.88)
            B_iin vin gnd I = max(0, I(Vsense)*max(0, V(vout,gnd))/(0.88*max(1.0, V(vin,gnd))))
            .ends X_MT3608
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="XL4015",
        model_name="X_XL4015",
        part_type="buck",
        spice_prefix="X",
        pin_order=("VIN", "GND", "VOUT", "FB"),
        aliases=(
            "XL4015",
            "XL4015E1",
            "XL4015E",
            "XL4015-E1",
        ),
        notes=(
            (
                "XLSEMI 8V-36V 180kHz 5A averaged behavioral Buck converter macro for "
                "DC/AC/startup convergence (Vref=1.25V, eff=88%, max_duty=0.92; excludes "
                "switching ripple, current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_XL4015 vin gnd vout fb
            Rfb_in fb gnd 1e7
            Riq vin gnd 8k
            * Averaged error amplifier regulating V(fb,gnd) -> 1.25V
            B_err n_err gnd V = 1000*(1.25 - V(fb,gnd))
            Rcomp n_err n_ctrl 1k
            Ccomp n_ctrl gnd 10n
            * Smoothly bounded output voltage in [0, 0.92*V(vin,gnd)]
            B_vout n_reg gnd V = 0.5*max(0.05, 0.92*max(0, V(vin,gnd)))*(1 + tanh((V(n_ctrl,gnd) - 0.5*max(0.05, 0.92*max(0, V(vin,gnd))))/max(0.05, 0.5*0.92*max(0, V(vin,gnd)))))
            Vsense n_reg n_int DC 0
            Rout n_int vout 0.04
            * Power-balanced input current draw (efficiency = 0.88)
            B_iin vin gnd I = max(0, I(Vsense)*max(0, V(vout,gnd))/(0.88*max(1.0, V(vin,gnd))))
            .ends X_XL4015
            """
        ),
    ),
    # ---- Domestic Rail-to-Rail / Zero-Drift Op-Amps ----
    BuiltinModelEntry(
        canonical_name="GS8552",
        model_name="X_GS8552",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("IN+", "IN-", "VCC", "VEE", "OUT"),
        aliases=(
            "GS8552",
            "GS8552-SR",
            "GS8552-MR",
            "GS8552-TR",
            "GS8552SR",
            "GS8554",
        ),
        notes=(
            (
                "Gainsil 1.5MHz zero-drift CMOS rail-to-rail op-amp averaged behavioral macro "
                "for DC/AC/startup convergence (GBW=1.5MHz, Aol=120dB, 20mV rail headroom; "
                "GS8554 quad variant shares the identical per-channel op-amp macro; excludes "
                "switching ripple, current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_GS8552 inp inn vcc vee out
            Rin inp inn 1e12
            Ricmp inp vee 1e12
            Ricmn inn vee 1e12
            Rq vcc vee 10k
            * Single-pole gain stage: Aol=1e6 (120dB), f_p=1.5Hz => GBW=1.5MHz
            G1 0 n_gain inp inn 1.0
            Rpole n_gain 0 1e6
            Cpole n_gain 0 106.1n
            * Smooth rail-to-rail output stage (20mV headroom)
            B_out n_drv 0 V = 0.5*((V(vcc)-0.02)+(V(vee)+0.02)) + 0.5*max(0.1, (V(vcc)-0.02)-(V(vee)+0.02))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-0.02)-(V(vee)+0.02))))
            Rout n_drv out 40
            .ends X_GS8552
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="TP1542",
        model_name="X_TP1542",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("IN+", "IN-", "VCC", "VEE", "OUT"),
        aliases=(
            "TP1542",
            "TP1542-SR",
            "TP1542-VR",
            "TP1542-TR",
            "TP1542SR",
            "TP1544",
        ),
        notes=(
            (
                "3PEAK 5MHz CMOS rail-to-rail op-amp averaged behavioral macro for DC/AC/startup "
                "convergence (GBW=5MHz, Aol=110dB, 30mV rail headroom; TP1544 quad variant shares "
                "the identical per-channel op-amp macro; excludes switching ripple, current-limit "
                "foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_TP1542 inp inn vcc vee out
            Rin inp inn 1e12
            Ricmp inp vee 1e12
            Ricmn inn vee 1e12
            Rq vcc vee 8k
            * Single-pole gain stage: Aol=3.162e5 (110dB), f_p=15.81Hz => GBW=5MHz
            G1 0 n_gain inp inn 0.3162
            Rpole n_gain 0 1e6
            Cpole n_gain 0 10.07n
            * Smooth rail-to-rail output stage (30mV headroom)
            B_out n_drv 0 V = 0.5*((V(vcc)-0.03)+(V(vee)+0.03)) + 0.5*max(0.1, (V(vcc)-0.03)-(V(vee)+0.03))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-0.03)-(V(vee)+0.03))))
            Rout n_drv out 35
            .ends X_TP1542
            """
        ),
    ),
    BuiltinModelEntry(
        canonical_name="SGM8552",
        model_name="X_SGM8552",
        part_type="opamp",
        spice_prefix="X",
        pin_order=("IN+", "IN-", "VCC", "VEE", "OUT"),
        aliases=(
            "SGM8552",
            "SGM8552XS8G",
            "SGM8552XS8G/TR",
            "SGM8552XMS8G",
            "SGM8552YN8G",
            "SGM8554",
        ),
        notes=(
            (
                "SG Micro 1.5MHz zero-drift CMOS rail-to-rail op-amp averaged behavioral macro "
                "for DC/AC/startup convergence (GBW=1.5MHz, Aol=120dB, 20mV rail headroom; "
                "SGM8554 quad variant shares the identical per-channel op-amp macro; excludes "
                "switching ripple, current-limit foldback, and thermal shutdown)."
            ),
        ),
        card=_card(
            """
            .subckt X_SGM8552 inp inn vcc vee out
            Rin inp inn 1e12
            Ricmp inp vee 1e12
            Ricmn inn vee 1e12
            Rq vcc vee 10k
            * Single-pole gain stage: Aol=1e6 (120dB), f_p=1.5Hz => GBW=1.5MHz
            G1 0 n_gain inp inn 1.0
            Rpole n_gain 0 1e6
            Cpole n_gain 0 106.1n
            * Smooth rail-to-rail output stage (20mV headroom)
            B_out n_drv 0 V = 0.5*((V(vcc)-0.02)+(V(vee)+0.02)) + 0.5*max(0.1, (V(vcc)-0.02)-(V(vee)+0.02))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-0.02)-(V(vee)+0.02))))
            Rout n_drv out 40
            .ends X_SGM8552
            """
        ),
    ),
)


# Fast lookup index by normalized key
_ALIAS_INDEX: dict[str, BuiltinModelEntry] = {}
for _entry in BUILTIN_MODELS:
    _ALIAS_INDEX[normalize_part_key(_entry.canonical_name)] = _entry
    _ALIAS_INDEX[normalize_part_key(_entry.model_name)] = _entry
    for _alias in _entry.aliases:
        _ALIAS_INDEX[normalize_part_key(_alias)] = _entry


def lookup_builtin_model(part_name: str) -> BuiltinModelEntry | None:
    """Look up a curated Tier 1 model by exact alias or normalized substring match."""
    if not part_name or not part_name.strip():
        return None

    key = normalize_part_key(part_name)
    if not key:
        return None

    if key in _ALIAS_INDEX:
        return _ALIAS_INDEX[key]

    # Secondary check: longest canonical/alias prefix match (e.g. "LM358PWR" -> "LM358")
    # Only match when the alias is at least 4 chars and starts the normalized key
    best_match: BuiltinModelEntry | None = None
    best_len = 0
    for alias_key, entry in _ALIAS_INDEX.items():
        if len(alias_key) >= 4 and key.startswith(alias_key) and len(alias_key) > best_len:
            best_match = entry
            best_len = len(alias_key)
    return best_match


def list_builtin_models() -> list[BuiltinModelEntry]:
    """Return all curated Tier 1 SPICE library entries."""
    return list(BUILTIN_MODELS)
