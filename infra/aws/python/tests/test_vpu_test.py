import json

import pytest

from research_datastream_aws.vpu_test import (
    load_overrides, main, module_addresses, override, parse_image_tags, pick, rewrite, set_image_tags,
)

CMD = (
    "runuser -l ec2-user -c 'export DS_TAG=1.7.1 && /home/ec2-user/datastreamcli/scripts/datastream "
    "-s DAILY -n 3 -F s3://bkt/forcings/v2.2_hydrofabric/ngen.DAILY/forcing_short_range/{init}/"
    "ngen.t{init}z.short_range.forcing.f001_f018.VPU_{vpu}.nc --FORCING_SOURCE NWM_V3_SHORT_RANGE_{init} "
    "-N s3://bkt/bmi/VPU_{vpu}/ngen-bmi-configs.tar.gz -g s3://bkt/gpkg/nextgen_VPU_{vpu}.gpkg "
    "--S3_BUCKET bkt --S3_PREFIX outputs/cfe_nom/v2.2_hydrofabric/ngen.DAILY/short_range/{init}/VPU_{vpu}'"
)


def schedule(init, vpu):
    execution = {
        "commands": [CMD.format(init=init, vpu=vpu)],
        "run_options": {"timeout_s": 3600},
        "instance_parameters": {
            "TagSpecifications": [{"ResourceType": "instance", "Tags": [
                {"Key": "Name", "Value": f"prod_VPU{vpu}"},
                {"Key": "Project", "Value": "datastream_FULLCONUS"},
            ]}],
        },
    }
    target = {"StateMachineArn": "arn:sm", "Name": "n", "Input": json.dumps(execution)}
    return {"name": f"short_range_fcst{init}_vpu{vpu}_schedule_cfe_nom_prod",
            "target": [{"input": json.dumps(target)}]}


def test_rewrite_pins_date_and_moves_output():
    ex = json.loads(json.loads(schedule("05", "16")["target"][0]["input"])["Input"])
    cmd = rewrite(ex, "20261015", "test/cicd/vpu-test/1")["commands"][0]
    assert "-s DAILY -e 202610150000" in cmd
    assert "ngen.20261015/forcing_short_range/05/" in cmd
    assert "--S3_PREFIX test/cicd/vpu-test/1/outputs/cfe_nom/v2.2_hydrofabric/ngen.20261015/" in cmd
    assert cmd.count("DAILY") == 1


def test_rewrite_resolves_restart_offset_from_pinned_date():
    ex = {"commands": ["datastream -s DAILY -F s3://b/ngen.DAILY/forcing_analysis_assim_extend/16/f.nc "
                       "--FORCING_SOURCE NWM_V3_ANALYSIS_ASSIM_EXTEND_16 "
                       "-t s3://b/ngen.{DAILY-28h:YYYYMMDD}/{DAILY-28h:HH}/channel_restart_{DAILY-28h:YYYYMMDD}_{DAILY-28h:HH}0000.nc "
                       "--S3_BUCKET b --S3_PREFIX out/ngen.DAILY/VPU_09"]}
    cmd = rewrite(ex, "20261015", "test/1")["commands"][0]
    assert "-t s3://b/ngen.20261014/12/channel_restart_20261014_120000.nc " in cmd
    assert cmd.count("DAILY") == 1


def test_rewrite_retags_and_leaves_input_alone():
    ex = json.loads(json.loads(schedule("00", "01")["target"][0]["input"])["Input"])
    out = rewrite(ex, "20261015", "t")
    tags = {t["Key"]: t["Value"] for t in out["instance_parameters"]["TagSpecifications"][0]["Tags"]}
    assert tags == {"Name": "vputest_prod_VPU01", "Project": "nrds_vpu_test"}
    assert "--S3_PREFIX outputs/" in ex["commands"][0]


def test_rewrite_turns_cheapo_off():
    ex = json.loads(json.loads(schedule("00", "01")["target"][0]["input"])["Input"])
    ex["run_options"]["ii_cheapo"] = True
    assert rewrite(ex, "20261015", "t")["run_options"]["ii_cheapo"] is False
    assert ex["run_options"]["ii_cheapo"] is True


def test_pick_init_00_per_run_type_and_vpu():
    scheds = [schedule(i, v) for i in ("12", "00", "06") for v in ("01", "10L")]
    picked = pick(scheds, ["short_range"], None)
    assert list(picked) == [("short_range", "01"), ("short_range", "10L")]
    assert picked[("short_range", "10L")]["schedule"] == "short_range_fcst00_vpu10L_schedule_cfe_nom_prod"
    assert list(pick(scheds, ["short_range"], ["10L"])) == [("short_range", "10L")]
    assert pick(scheds, ["medium_range"], None) == {}


def test_pick_falls_back_to_earliest_init():
    picked = pick([schedule("16", "01"), schedule("18", "01")], ["short_range"], None)
    assert picked[("short_range", "01")]["schedule"].startswith("short_range_fcst16_")


def test_module_addresses(tmp_path):
    tf = tmp_path / "main.tf"
    tf.write_text('module "cfe_nom_schedules" {\n  source = "./datastreams/cfe-nom"\n}\n'
                  'module "nrds_orchestration" {\n  source = "../../modules/orchestration"\n}\n')
    assert module_addresses(tf) == {"cfe-nom": "module.cfe_nom_schedules"}


def execution(vpu="17"):
    return json.loads(json.loads(schedule("00", vpu)["target"][0]["input"])["Input"])


def test_override_replaces_matching_flags_only(tmp_path):
    f = tmp_path / "o.txt"
    f.write_text("# candidate\n* -g 17 s3://t/nextgen_VPU_17.gpkg\ncfe-nom -N 17 s3://t/cfe.tar.gz\n"
                 "lstm_0 -N 17 s3://t/lstm.tar.gz\n* -g 16 s3://t/16.gpkg\n")
    ex = execution("17")
    applied = override(ex, "cfe-nom", "17", load_overrides(f))
    cmd = ex["commands"][0]
    assert applied == ["-g s3://t/nextgen_VPU_17.gpkg", "-N s3://t/cfe.tar.gz"]
    assert "-g s3://t/nextgen_VPU_17.gpkg " in cmd and "-N s3://t/cfe.tar.gz " in cmd
    assert "lstm" not in cmd and "16.gpkg" not in cmd
    assert "-F s3://bkt/forcings" in cmd


def test_override_after_rewrite_keeps_value_verbatim(tmp_path):
    ex = rewrite(execution("17"), "20261015", "t")
    override(ex, "cfe-nom", "17", [("*", "-g", "*", "s3://t/DAILY/nextgen_VPU_17.gpkg")])
    assert "-g s3://t/DAILY/nextgen_VPU_17.gpkg " in ex["commands"][0]


def test_override_wildcard_skips_absent_flag_named_one_fails():
    ex = execution("17")
    assert override(ex, "routing-only", "17", [("*", "-R", "17", "x")]) == []
    with pytest.raises(SystemExit):
        override(ex, "cfe-nom", "17", [("cfe-nom", "-R", "17", "x")])


def test_load_overrides_rejects_malformed(tmp_path):
    f = tmp_path / "o.txt"
    f.write_text("cfe-nom 17 s3://x\n")
    with pytest.raises(SystemExit):
        load_overrides(f)
        

def test_parse_image_tags():
    assert parse_image_tags("DS_TAG=1.7.4 NGIAB_TAG=v2.0.0") == {"DS_TAG": "1.7.4", "NGIAB_TAG": "v2.0.0"}
    assert parse_image_tags("") == {}
    with pytest.raises(SystemExit):
        parse_image_tags("TEEHR_TAG=latest")


def test_set_image_tags_replaces_the_exported_tag():
    ex = execution()
    assert set_image_tags(ex, {"DS_TAG": "1.7.4"}) == ["awiciroh/datastream:1.7.4"]
    assert "export DS_TAG=1.7.4 &&" in ex["commands"][0]
    assert "1.7.1" not in ex["commands"][0]


def test_set_image_tags_replaces_images_in_docker_commands():
    ex = {"commands": [
        "docker run --rm awiciroh/datastream:1.7.0 python3 configure.py",
        "docker run --rm awiciroh/forcingprocessor:2.2.1 python3 processor.py",
    ]}
    applied = set_image_tags(ex, {"DS_TAG": "1.7.4", "FP_TAG": "2.3.2"})
    assert applied == ["awiciroh/datastream:1.7.4", "awiciroh/forcingprocessor:2.3.2"]
    assert ex["commands"] == [
        "docker run --rm awiciroh/datastream:1.7.4 python3 configure.py",
        "docker run --rm awiciroh/forcingprocessor:2.3.2 python3 processor.py",
    ]


def test_set_image_tags_reports_only_images_the_template_uses():
    ex = execution()
    assert set_image_tags(ex, {"DS_TAG": "1.7.4", "NGIAB_TAG": "v2.0.0"}) == ["awiciroh/datastream:1.7.4"]


def test_select_runs_on_the_candidate_ami_with_its_tags(tmp_path, capsys):
    tf = tmp_path / "main.tf"
    tf.write_text('module "cfe_nom_schedules" {\n  source = "./datastreams/cfe-nom"\n}\n')
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"planned_values": {"root_module": {"child_modules": [{
        "address": "module.cfe_nom_schedules",
        "resources": [{"type": "aws_scheduler_schedule", "values": schedule("00", "06")}],
    }]}}}))

    main(["select", str(plan), "cfe-nom", "--main-tf", str(tf), "--out-dir", str(tmp_path / "out"),
          "--date", "20261015", "--ami-id", "ami-0candidate", "--image-tags", "DS_TAG=1.7.4"])

    matrix = json.loads(capsys.readouterr().out)
    assert matrix[0]["overrides"] == ["awiciroh/datastream:1.7.4", "ImageId ami-0candidate"]
    ex = json.loads((tmp_path / "out" / matrix[0]["file"]).read_text())
    assert ex["instance_parameters"]["ImageId"] == "ami-0candidate"
    assert "DS_TAG=1.7.4" in ex["commands"][0]
