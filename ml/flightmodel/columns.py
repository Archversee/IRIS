"""Which dataset-A columns a model uses. Rule-relative and person-relative only (no raw
values, no names, no ids, no time of day), so a model can carry over to other
rules, aircraft and trainees (docs/ML_DATA_FORMAT.md §2)."""
TARGET = "breach_in_10s"
CAT = ["metric", "rule_kind", "severity", "phase", "lesson_id"]
TREND = ["margin", "rate_toward", "time_to_limit_s", "band_pos", "edge_s", "rule_active_s", "phase_s",
         "breaches_before", "settling", "ias_trend_5s", "ias_sd_10s", "vs_trend_5s", "vs_sd_10s", "bank_trend_5s",
         "bank_sd_10s", "alt_trend_5s", "alt_sd_10s", "throttle", "elev", "ail", "rud", "control_activity_10s",
         "reversals_30s", "since_callout_s", "callouts_60s", "since_callout_metric_s", "days_since_last_flight"]
GAZE = ["gaze_valid_10s", "share_airspeed_10s", "share_altimeter_10s", "share_attitude_10s", "share_vsi_10s",
        "share_outside_10s", "since_look_airspeed_s", "since_look_altimeter_s", "since_look_attitude_s",
        "since_look_vsi_s", "since_look_outside_s", "since_look_rule_s", "gaze_spread_10s", "longest_dwell_10s",
        "fix_rate_20s", "blink_rate_20s", "wl_z_trainee", "wl_trend_10s", "has_eye"]
FULL = TREND + GAZE
