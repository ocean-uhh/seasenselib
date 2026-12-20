import logging
from pathlib import Path
from types import SimpleNamespace
import warnings

import numpy as np

from seasenselib.readers import sbe_cnv_reader
from seasenselib.readers.sbe_cnv_reader import SbeCnvReader


CNV_HEADER = "\n".join(
    [
        "# interval = seconds: 15",
        "# start_time = May 04 2026 08:00:01 [Instrument's time stamp, first data scan]",
    ]
)


def _calculate_time_coordinates(xarray_data, max_count=None):
    reader = object.__new__(SbeCnvReader)
    cnv = SimpleNamespace(header=CNV_HEADER, date=None)
    if max_count is None:
        max_count = len(next(iter(xarray_data.values())))
    coords = reader._SbeCnvReader__calculate_time_coordinates(  # noqa: SLF001
        xarray_data,
        cnv,
        max_count,
    )
    return reader, coords


def test_timek_is_used_for_time_coordinate_before_pipeline_mapping():
    data = {
        "temperature": np.arange(4),
        "timeK": np.array(
            [
                831196801.0,
                831196816.0,
                831196832.0,
                831196846.0,
            ]
        ),
    }

    reader, coords = _calculate_time_coordinates(data)

    expected = np.array(
        [
            "2026-05-04T08:00:01",
            "2026-05-04T08:00:16",
            "2026-05-04T08:00:32",
            "2026-05-04T08:00:46",
        ],
        dtype="datetime64[ns]",
    )
    np.testing.assert_array_equal(coords, expected)
    np.testing.assert_array_equal(
        np.diff(coords).astype("timedelta64[s]").astype(int),
        np.array([15, 16, 14]),
    )
    assert reader._time_coordinate_source_name == "timeK"
    assert reader._time_coordinate_source_type == "seconds_since_2000"


def test_times_is_preferred_over_timeq_when_both_are_present():
    data = {
        "timeQ": np.array([831196801.0, 831196801.0, 831196802.0]),
        "timeS": np.array([0.0, 0.5, 1.0]),
    }

    reader, coords = _calculate_time_coordinates(data)

    expected = np.array(
        [
            "2026-05-04T08:00:01",
            "2026-05-04T08:00:01.500000000",
            "2026-05-04T08:00:02",
        ],
        dtype="datetime64[ns]",
    )
    np.testing.assert_array_equal(coords, expected)
    assert reader._time_coordinate_source_name == "timeS"
    assert reader._time_coordinate_source_type == "seconds_since_start_time"


def test_interval_fallback_is_used_only_without_time_source_channel():
    data = {"temperature": np.arange(4)}

    reader, coords = _calculate_time_coordinates(data, max_count=4)

    expected = np.array(
        [
            "2026-05-04T08:00:01",
            "2026-05-04T08:00:16",
            "2026-05-04T08:00:31",
            "2026-05-04T08:00:46",
        ],
        dtype="datetime64[ns]",
    )
    np.testing.assert_array_equal(coords, expected)
    assert reader._time_coordinate_source_name == "start_time + interval"
    assert reader._time_coordinate_source_type == "start_time_plus_interval"


def test_pkg_resources_deprecation_warning_is_suppressed():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with sbe_cnv_reader._suppress_pkg_resources_deprecation():  # noqa: SLF001
            warnings.warn(
                "pkg_resources is deprecated as an API. See setuptools docs.",
                UserWarning,
            )

    assert caught == []


def test_preserve_root_logging_restores_basic_config_changes():
    root_logger = logging.getLogger()
    original_level = root_logger.level
    original_handlers = list(root_logger.handlers)

    try:
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
        root_logger.setLevel(logging.WARNING)

        with sbe_cnv_reader._preserve_root_logging():  # noqa: SLF001
            logging.basicConfig(level=logging.INFO)

        assert root_logger.level == logging.WARNING
        assert root_logger.handlers == []
    finally:
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            if handler not in original_handlers:
                handler.close()
        for handler in original_handlers:
            root_logger.addHandler(handler)
        root_logger.setLevel(original_level)


def test_capture_pycnv_stdout_routes_prints_to_debug(caplog, capsys):
    with caplog.at_level(
        logging.DEBUG,
        logger="seasenselib.readers.sbe_cnv_reader",
    ):
        with sbe_cnv_reader._capture_pycnv_stdout():  # noqa: SLF001
            print("Computing date")

    captured = capsys.readouterr()

    assert captured.out == ""
    assert "pycnv stdout: Computing date" in caplog.text


def test_controlled_pycnv_logging_filters_and_restores_logger(caplog):
    pycnv_logger = logging.getLogger("pycnv")
    pycnv_logger.setLevel(logging.WARNING)
    pycnv_logger.propagate = True

    with caplog.at_level(
        logging.DEBUG,
        logger="seasenselib.readers.sbe_cnv_reader",
    ):
        with sbe_cnv_reader._controlled_pycnv_logging(logging.ERROR):  # noqa: SLF001
            assert pycnv_logger.level == logging.NOTSET
            assert pycnv_logger.propagate is False
            pycnv_logger.info("hidden info")
            pycnv_logger.error("visible error")
            pycnv_logger.setLevel(logging.WARNING)
            pycnv_logger.propagate = True

    assert "hidden info" not in caplog.text
    assert "pycnv: visible error" in caplog.text
    handler = sbe_cnv_reader._pycnv_thread_local_handler  # noqa: SLF001
    assert handler is not None
    assert handler in pycnv_logger.handlers
    assert handler.get_active_forwarder() is None
    assert pycnv_logger.propagate is False
    assert pycnv_logger.level == logging.NOTSET


# ---------------------------------------------------------------------------
# Sensor metadata from the CNV <Sensors> block
# ---------------------------------------------------------------------------

_FIXTURES = Path(__file__).parent / "fixtures"
# Header and first five scans of lp04.cnv (SBE19plus s/n 7321, 2013).
_LP04_CNV = _FIXTURES / "lp04_header.cnv"


def _cnv_header(path):
    """Return the ``#``/``*`` header of a CNV file, up to and including ``*END*``."""
    text = path.read_text(encoding="latin-1")
    return text.split("*END*")[0]


def _sensor_metadata(header, *, regex_fallback=False):
    """Call the reader's private sensor-metadata extractor on a raw header."""
    reader = object.__new__(SbeCnvReader)
    if regex_fallback:
        return reader._SbeCnvReader__extract_sensor_metadata_from_regex(header)  # noqa: SLF001
    return reader._SbeCnvReader__extract_sensor_metadata_from_xml(header)  # noqa: SLF001


# A minimal <Sensors> block exercising the three shapes a channel can take:
# a conventionally-named sensor, a sensor whose tag does not end in "Sensor",
# and a genuinely unused channel.
_SYNTHETIC_HEADER = "\n".join(
    [
        '# <Sensors count="4" >',
        '#   <sensor Channel="1" >',
        "#     <!-- Frequency 0, Temperature -->",
        '#     <TemperatureSensor SensorID="55" >',
        "#       <SerialNumber>4823</SerialNumber>",
        "#       <CalibrationDate>07-May-21</CalibrationDate>",
        "#     </TemperatureSensor>",
        "#   </sensor>",
        '#   <sensor Channel="2" >',
        "#     <!-- A/D voltage 0, Turbidity Meter, WET Labs, ECO-NTU -->",
        '#     <TurbidityMeter SensorID="67" >',
        "#       <SerialNumber>FLNTURTD-3219</SerialNumber>",
        "#       <CalibrationDate>11-Jul-13</CalibrationDate>",
        "#     </TurbidityMeter>",
        "#   </sensor>",
        '#   <sensor Channel="3" >',
        "#     <!-- A/D voltage 1, Transmissometer, WET Labs C-Star -->",
        '#     <WET_LabsCStar SensorID="71" >',
        "#       <SerialNumber>2033</SerialNumber>",
        "#     </WET_LabsCStar>",
        "#   </sensor>",
        '#   <sensor Channel="4" >',
        "#     <!-- A/D voltage 2, Free -->",
        "#   </sensor>",
        "# </Sensors>",
    ]
)


def test_sensor_metadata_captures_tags_not_ending_in_sensor():
    """TurbidityMeter and WET_LabsCStar are real sensors with non-"Sensor" tags.

    Matching on a tag name ending in "Sensor" drops the entire entry -- serial,
    calibration date and SensorID -- and leaves a populated channel looking
    exactly like a free one.
    """
    meta = _sensor_metadata(_SYNTHETIC_HEADER)

    assert meta[2]["sensor_type"] == "TurbidityMeter"
    assert meta[2]["serial_number"] == "FLNTURTD-3219"
    assert meta[2]["sensor_id"] == "67"
    assert meta[2]["calibration_date"] == "11-Jul-13"

    assert meta[3]["sensor_type"] == "WET_LabsCStar"
    assert meta[3]["serial_number"] == "2033"
    assert meta[3]["sensor_id"] == "71"


def test_conventionally_named_sensor_is_unaffected():
    meta = _sensor_metadata(_SYNTHETIC_HEADER)

    assert meta[1]["sensor_type"] == "TemperatureSensor"
    assert meta[1]["serial_number"] == "4823"
    assert meta[1]["sensor_id"] == "55"
    assert "channel_free" not in meta[1]


def test_free_channel_is_marked_and_distinguishable_from_a_populated_one():
    """A free channel must be positively marked, not merely empty.

    Without this, a channel whose sensor failed to parse is indistinguishable
    from a channel that genuinely carries no sensor.
    """
    meta = _sensor_metadata(_SYNTHETIC_HEADER)

    assert meta[4]["channel_free"] is True
    assert "sensor_type" not in meta[4]
    assert "serial_number" not in meta[4]

    populated = [ch for ch in (1, 2, 3)]
    assert all("channel_free" not in meta[ch] for ch in populated)


def test_lp04_fixture_turbidity_channel_is_captured():
    """The lp04 header carries a TurbidityMeter on channel 6."""
    meta = _sensor_metadata(_cnv_header(_LP04_CNV))

    assert meta[6]["sensor_type"] == "TurbidityMeter"
    assert meta[6]["serial_number"] == "2667"


def test_one_device_on_two_channels_keeps_both_entries():
    """lp04's WET Labs FLNTU serves the fluorometer and turbidity channels.

    A serial appearing on two channels is one physical instrument, and both
    channels must retain it -- dropping either loses the link between the
    measurement and the hardware.
    """
    meta = _sensor_metadata(_cnv_header(_LP04_CNV))

    assert meta[5]["sensor_type"] == "FluoroWetlabECO_AFL_FL_Sensor"
    assert meta[5]["serial_number"] == meta[6]["serial_number"] == "2667"


# A regex-fallback header exercising the cases the fallback used to mishandle:
# SensorID after another attribute, a whitespace-padded serial, a sensor with
# neither serial nor SensorID, and a genuinely free channel.
_REGEX_FALLBACK_HEADER = "\n".join(
    [
        '# <Sensors count="3" >',
        '#   <sensor Channel="1" >',
        '#     <TurbidityMeter Manufacturer="WET Labs" SensorID="67" >',
        "#       <SerialNumber>  2667  </SerialNumber>",
        "#     </TurbidityMeter>",
        "#   </sensor>",
        '#   <sensor Channel="2" >',
        "#     <PressureSensor >",
        "#     </PressureSensor>",
        "#   </sensor>",
        '#   <sensor Channel="3" >',
        "#     <!-- A/D voltage 2, Free -->",
        "#   </sensor>",
        "# </Sensors>",
    ]
)


def test_regex_fallback_matches_sensorid_in_any_attribute_position():
    """SensorID is found and the serial trimmed even when SensorID is not first."""
    meta = _sensor_metadata(_REGEX_FALLBACK_HEADER, regex_fallback=True)

    assert meta[1]["sensor_type"] == "TurbidityMeter"
    assert meta[1]["sensor_id"] == "67"
    assert meta[1]["serial_number"] == "2667"


def test_regex_fallback_keeps_sensor_without_serial_or_id():
    """A sensor element lacking serial and SensorID is still a sensor, not free."""
    meta = _sensor_metadata(_REGEX_FALLBACK_HEADER, regex_fallback=True)

    assert meta[2]["sensor_type"] == "PressureSensor"
    assert "sensor_id" not in meta[2]
    assert "channel_free" not in meta[2]


def test_regex_fallback_marks_only_genuinely_free_channel():
    """channel_free is set when there is no child element, not when serial is absent."""
    meta = _sensor_metadata(_REGEX_FALLBACK_HEADER, regex_fallback=True)

    assert meta[3]["channel_free"] is True
    assert "sensor_type" not in meta[3]


def test_regex_fallback_agrees_with_xml_path():
    """The two extraction paths must not drift apart.

    They are independent implementations of the same parse, and the tag-name
    assumption was wrong in both. Comparing them keeps a fix to one from
    silently leaving the other broken.
    """
    header = _cnv_header(_LP04_CNV)
    from_xml = _sensor_metadata(header)
    from_regex = _sensor_metadata(header, regex_fallback=True)

    assert set(from_xml) == set(from_regex)
    for channel, xml_meta in from_xml.items():
        regex_meta = from_regex[channel]
        for key in ("sensor_type", "sensor_id", "serial_number"):
            assert xml_meta.get(key) == regex_meta.get(key), (
                f"channel {channel} disagrees on {key}"
            )
