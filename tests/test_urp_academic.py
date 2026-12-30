"""Offline tests for additional URP academic services and parsers."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import (
    parse_course_selection_step,
    parse_graduation_documents,
    parse_graduation_status,
    parse_student_registration_html,
    parse_student_transcript_html,
    parse_survey_plans,
    parse_thesis_categories_html,
    parse_thesis_detail_html,
    parse_thesis_plan_html,
    parse_thesis_search_result_html,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.urp_workflows import (
    parse_my_workflow_applications,
    parse_workflow_template_fields,
    parse_workflow_templates,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_urp_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="ASP.NET_SessionId", value="urp", domain="urp.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    return vault


def test_parse_student_status_and_transcript_ignore_page_pii() -> None:
    register_html = """
    <html><body><p>姓名：測試同學 學號：S00000001</p><script>
    $scope.registerData = results; // comment before JSON
    $scope.registerData = [{"Seme_SemeYear":2025,"Seme_Semester":"第一學期",
      "Coll":"金融學學士","Sdrg_StudStatus":"修讀","Sdrg_LiveStatus":"在學",
      "Sdrg_GradStatus":"未畢業","Sdrg_RegiStatus":"註冊","Sdrg_NewestStatus":true}];
    </script></body></html>
    """
    reg = parse_student_registration_html(register_html)
    assert reg["count"] == 1
    assert reg["records"][0]["registration_status"] == "註冊"
    assert reg["records"][0]["is_latest"] is True

    transcript_html = """
    <html><body><p>姓名：測試同學 學號：S00000001</p>
    <span>尚有未完成的問卷,請盡快完成才可以查看成績!</span><script>
    $scope.studentTranscript = [{"SemeSemeYear":2025,"SemeSemesterInCurrentLanguage":"第一學期",
      "Coll":"金融學學士","SdrgLiveStatus":"在學","IsScoreExist":true,
      "CanDownloadTranscript":false,"SdrgNewestStatus":true}];
    $scope.surveyScoreLimitedDtoList = [{"SemeYear":2025,"Semester":"10","IsLimitedCheckScore":true}];
    </script></body></html>
    """
    transcript = parse_student_transcript_html(transcript_html)
    assert transcript["transcript_count"] == 1
    assert transcript["downloadable_count"] == 0
    assert transcript["transcripts"][0]["download_status"] == "尚未公告"
    assert transcript["pending_survey_warning"] is True
    assert transcript["score_view_limited_semesters"] == [
        {"academic_year": 2025, "semester": "第一學期"}
    ]
    dumped = json.dumps(transcript, ensure_ascii=False)
    assert "測試同學" not in dumped
    assert "S00000001" not in dumped


def test_thesis_parsers() -> None:
    assert parse_thesis_plan_html("<div id='content-body'><h3>目前暫無計畫</h3></div>") == {
        "has_plan": False,
        "message": "目前暫無計畫",
        "tables": [],
        "links": [],
    }
    plan = parse_thesis_plan_html(
        "<div id='content-body'><table><tr><th>題目</th></tr><tr><td>論文 A</td></tr></table></div>"
    )
    assert plan["has_plan"] is True
    assert plan["tables"][0]["rows"] == [["論文 A"]]

    categories_html = """
    <a href="/thesisManagement/ThesBase/SearchResult?searchId=FDS&searchKey=數據科學學院&searchType=Sdept">數據科學學院 [556]</a>
    <a href="/thesisManagement/ThesBase/SearchResult?searchId=FDS&searchKey=數據科學學院&searchType=Sdept">數據科學學院 [556]</a>
    <a href="/thesisManagement/ThesBase/SearchResult?searchId=9-1&searchKey=數據科學&searchType=AcademicSubjectGroup">數據科學 [446]</a>
    """
    cats = parse_thesis_categories_html(categories_html)
    assert cats["count"] == 2
    assert cats["categories"][0] == {
        "label": "數據科學學院",
        "count": 556,
        "search_id": "FDS",
        "search_key": "數據科學學院",
        "search_type": "Sdept",
    }

    result_html = """
    <table id="tblList">
      <tr><th>序號</th><th>論文題目</th><th>作者</th><th>指導教授</th><th>年度</th><th>學位</th><th>電子全文</th></tr>
      <tr><td></td><td><a href="/thesisManagement/ThesBase/TopicDetail/18113">論文 A</a></td>
      <td>作者甲</td><td>指導乙</td><td>2023</td><td>碩士</td><td>下載</td></tr>
    </table>
    """
    results = parse_thesis_search_result_html(result_html)
    assert results["total_results"] == 1
    assert results["results"][0]["thesis_id"] == 18113
    assert results["results"][0]["title"] == "論文 A"
    assert results["results"][0]["fulltext_status"] == "下載"
    with pytest.raises(AppError) as search_err:
        parse_thesis_search_result_html("<div>對不起！ 可能是網路問題或您的資料輸入有誤</div>")
    assert search_err.value.code == "thesis_search_failed"

    detail_html = """
    <div class="rwdtable topic">
      <div class="tr"><div class="th"><label>作者</label></div><div class="td">作者甲</div></div>
      <div class="tr"><div class="th"><label>指導教授</label></div><div class="td">指導乙</div></div>
      <div class="tr"><div class="th"><label>學院</label></div><div class="td">數據科學學院</div></div>
      <div class="tr"><div class="th"><label>論文中文題目</label></div><div class="td">論文 A</div></div>
      <div class="tr"><div class="th"><label>電子全文</label></div><div class="td">公開日期：29/5/2027</div></div>
      <div class="tr"><div class="th"><label>中文摘要</label></div><div class="td">這是一段摘要。</div></div>
    </div>
    """
    detail = parse_thesis_detail_html(detail_html)
    assert detail["title_cn"] == "論文 A"
    assert detail["fulltext_status"] == "公開日期：29/5/2027"
    assert detail["abstract_cn"] == "這是一段摘要。"
    assert detail["trust"] == "external"


def test_graduation_survey_and_course_selection_parsers() -> None:
    assert parse_graduation_status("notGraduated") == {
        "status": "notGraduated",
        "eligible": False,
        "message": "僅開放畢業學生下載",
    }
    docs = parse_graduation_documents(
        [
            {
                "Para_PhsiName": "StudScoreGradForStudent",
                "Para_DispName": "畢業成績單(英)",
                "Para_DispNameInEnglish": "Final Transcript",
                "Email": "secret@example.test",
            }
        ]
    )
    assert docs[0]["document_id"] == "StudScoreGradForStudent"
    assert "Email" not in docs[0]
    assert "secret@example.test" not in json.dumps(docs, ensure_ascii=False)

    plans = parse_survey_plans(
        [
            {
                "id": "p1",
                "name": "Course evaluation",
                "academicYear": 2026,
                "endDatetime": "2026-12-31T00:00:00Z",
                "planStatus": "InProgress",
                "targets": {"targetId": "T1", "name": "Finance"},
                "respondentId": "F24000000000",
            }
        ]
    )
    assert plans[0]["plan_id"] == "p1"
    assert plans[0]["target"] == {"target_id": "T1", "name": "Finance"}
    assert "respondentId" not in plans[0] or plans[0]["respondentId"] != "F24000000000"

    step = parse_course_selection_step(
        {
            "SemeYear": 2026,
            "SemeSter": "20",
            "ScasNo": 1126,
            "StepNo": 3,
            "StepEnterType": "VLUN",
            "ScasTitle": "選課",
            "StepTitle": "正式階段",
            "StepStartDate": "2026-12-18T18:00:00",
            "StepEndDate": "2026-12-23T10:00:00",
            "IsInClassSelectStep": False,
            "ScasAnnouncement": "公告內容",
            "StepAnnouncement": "階段說明",
            "ScasStepTargetDtos": [
                {
                    "TargetName": "金融學院",
                    "SemeGrade": "3",
                    "Status": "進行中",
                    "IsDisplay": True,
                }
            ],
        }
    )
    assert step["semester"] == "第二學期"
    assert step["enter_type_label"] == "志願加選"
    assert step["targets"][0]["target_name"] == "金融學院"


def test_workflow_parsers_strip_applicant_identity() -> None:
    templates_html = """
    <table><tbody>
      <tr><td data-title="名稱"><span class="form-template-name">學生活動空間租借</span></td>
      <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=3859">發起申請</a></td>
      <td data-title="描述"><div>租用學生活動空間</div></td></tr>
      <td data-title="名稱"><span class="form-template-name">另一個表單</span></td>
      <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=4000">發起申請</a></td>
      <td data-title="描述"><div>說明</div></td></tr>
    </tbody></table>
    """
    templates = parse_workflow_templates(templates_html)
    assert [t["template_id"] for t in templates] == ["3859", "4000"]
    assert templates[0]["description"] == "租用學生活動空間"

    my_html = """
    <table>
      <tr><th>標題</th><th>表單名稱</th><th>遞交人</th><th>所屬部門</th><th>狀態</th><th>提交時間</th></tr>
      <tr>
        <td><a href="/urp/ican/workflow/abc/history-task">364503 - 測試同學/S00000001 - 圖書館研討室借用</a></td>
        <td>圖書館研討室借用</td><td>測試同學</td><td>圖書館</td><td>完成</td><td>2026-12-15 13:38</td>
      </tr>
    </table>
    """
    mine = parse_my_workflow_applications(my_html)
    assert mine == [
        {
            "application_no": "364503",
            "form_name": "圖書館研討室借用",
            "department": "圖書館",
            "status": "完成",
            "submitted_at": "2026-12-15 13:38",
            "detail_path": "/urp/ican/workflow/abc/history-task",
        }
    ]
    assert "測試同學" not in json.dumps(mine, ensure_ascii=False)
    assert "S00000001" not in json.dumps(mine, ensure_ascii=False)

    form_html = """
    <input type="hidden" name="form-json" value='{"fields":[
      {"id":"f1","name":"用途","type":"select","options":["自習","會議"],"constraints":[{"type":"not_null"}]},
      {"id":"f2","name":"附件","type":"upload","constraints":[]}
    ]}' />
    <input id="create-for-no" value="S00000001" />
    """
    fields = parse_workflow_template_fields(form_html)
    assert fields[0]["required"] is True
    assert fields[0]["options"] == ["自習", "會議"]
    assert "S00000001" not in json.dumps(fields, ensure_ascii=False)


class _FakeTronClass:
    def __init__(self) -> None:
        self.urls = {
            "畢業文件下載": (
                "https://urp.cityu.edu.mo/Edurp.web/outerLoginForStudent"
                "?goto=GraduationDocDownload&other=EDURP_TOKEN"
            ),
            "學籍資訊": "https://urp.cityu.edu.mo/AcadeService/MVC/StudData/DormConfirm",
            "論文計劃": "https://urp.cityu.edu.mo/thesisManagement/StudentHome/PlanList",
            "論文庫": "https://urp.cityu.edu.mo/thesisManagement/ThesBase?x2z=THESIS_TOKEN",
        }

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.urls:
                return self.urls[keyword]
        return None


def test_additional_urp_services_with_mock(isolated_env: Path) -> None:
    register_html = """
    <script>$scope.registerData = [{"Seme_SemeYear":2025,"Seme_Semester":"第一學期",
      "Coll":"金融學學士","Sdrg_StudStatus":"修讀","Sdrg_LiveStatus":"在學",
      "Sdrg_GradStatus":"未畢業","Sdrg_RegiStatus":"註冊","Sdrg_NewestStatus":true}];</script>
    """
    transcript_html = """
    <script>$scope.studentTranscript = [{"SemeSemeYear":2025,
      "SemeSemesterInCurrentLanguage":"第一學期","Coll":"金融學學士",
      "SdrgLiveStatus":"在學","IsScoreExist":true,"CanDownloadTranscript":true,
      "SdrgNewestStatus":true}];</script>
    """
    plan_html = "<div id='content-body'><h3>目前暫無計畫</h3></div>"
    categories_html = """
    <a href="/thesisManagement/ThesBase/SearchResult?searchId=3-2&searchKey=服務業管理&searchType=AcademicSubjectGroup">服務業管理 [43]</a>
    <a href="/thesisManagement/ThesBase/SearchResult?searchId=FDS&searchKey=數據科學學院&searchType=Sdept">數據科學學院 [556]</a>
    """
    search_result_html = """
    <table id="tblList">
      <tr><th>序號</th><th>論文題目</th><th>作者</th><th>指導教授</th><th>年度</th><th>學位</th><th>電子全文</th></tr>
      <tr><td></td><td><a href="/thesisManagement/ThesBase/TopicDetail/11643">論文題目</a></td>
      <td>作者</td><td>指導教授</td><td>2018</td><td>碩士</td><td>下載</td></tr>
    </table>
    """
    detail_html = """
    <div class="rwdtable topic">
      <div class="tr"><div class="th"><label>作者</label></div><div class="td">作者</div></div>
      <div class="tr"><div class="th"><label>論文中文題目</label></div><div class="td">論文題目</div></div>
    </div>
    """
    workflow_list_html = """
    <td data-title="名稱"><span class="form-template-name">學生活動空間租借</span></td>
    <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=3859">發起申請</a></td>
    <td data-title="描述"><div>租用學生活動空間</div></td></tr>
    """
    workflow_form_html = """
    <input type="hidden" name="form-json" value='{"fields":[
      {"id":"f1","name":"租借空間","type":"text","constraints":[{"type":"not_null"}]}
    ]}' />
    """
    workflow_my_html = """
    <table><tr>
      <td><a href="/urp/ican/workflow/abc/history-task">364503 - 測試同學/S00000001 - 圖書館研討室借用</a></td>
      <td>圖書館研討室借用</td><td>測試同學</td><td>圖書館</td><td>完成</td><td>2026-12-15 13:38</td>
    </tr></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>login</html>")
        if path == "/Edurp.Web/api/acade/login/Student":
            assert request.method == "POST"
            assert json.loads(request.content.decode("utf-8"))["other"] == "EDURP_TOKEN"
            return httpx.Response(200, json={"Role": "Student"})
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(
                200,
                json=[{"id": 9, "name": "教學評價", "path": "survey"}],
            )
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/9":
            return httpx.Response(
                200,
                json="https://urp.cityu.edu.mo/survey?other=SURVEY_TOKEN",
            )
        if path == "/Edurp.Web/api/acade/GraduateDocDownload/GraduationStatus":
            return httpx.Response(200, json="notGraduated")
        if path == "/Edurp.Web/api/acade/GraduateDocDownload/GetExportFilePara":
            return httpx.Response(
                200,
                json=[
                    {
                        "Para_PhsiName": "StudScoreGradForStudent",
                        "Para_DispName": "畢業成績單(英)",
                        "Para_DispNameInEnglish": "Final Transcript",
                    }
                ],
            )
        if path == "/survey-management-api/api/users/verify":
            return httpx.Response(200, json={"access_token": "ACCESS_TOKEN"})
        if path == "/survey-management-api/api/users/me":
            assert request.headers.get("authorization") == "Bearer ACCESS_TOKEN"
            return httpx.Response(200, json={"id": "USER_ID", "menu": []})
        if path == "/survey-management-api/api/seme/type/me":
            return httpx.Response(200, json="10")
        if path == "/survey-service-api/api/v1/plans/me/canWrite":
            assert request.headers.get("authorization") == "Bearer ACCESS_TOKEN"
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "PLAN1",
                        "name": "課程評價",
                        "academicYear": 2026,
                        "endDatetime": "2026-12-31T00:00:00Z",
                        "planStatus": "InProgress",
                        "targets": {"targetId": "T1", "name": "金融學"},
                    }
                ],
            )
        if path == "/survey-management-api/api/system-setting":
            assert request.url.params["keys"] == "Survey.IsShowExpiredSurvey"
            return httpx.Response(200, json={"surveyIsShowExpiredSurvey": "true"})
        if path == "/survey-service-api/api/v1/plans/me":
            pytest.fail("Unexpected general survey-history request")
        if path == "/survey-service-api/api/v1/plans/me/expired":
            return httpx.Response(500, text="sort error")
        if path == "/AcadeService/MVC/StudData/DormConfirm":
            return httpx.Response(200, text="<html>menu</html>")
        if path == "/AcadeService/MVC/StudData/RegisterData":
            return httpx.Response(200, text=register_html)
        if path == "/AcadeService/MVC/StudData/StudentTranscript":
            return httpx.Response(200, text=transcript_html)
        if path == "/thesisManagement/StudentHome/PlanList":
            return httpx.Response(200, text=plan_html)
        if path == "/thesisManagement/ThesBase":
            return httpx.Response(200, text="<html>thesis base</html>")
        if path == "/thesisManagement/ThesBase/EasySearch":
            return httpx.Response(200, text=categories_html)
        if path == "/thesisManagement/ThesBase/SearchResult":
            return httpx.Response(200, text=search_result_html)
        if path == "/thesisManagement/ThesBase/TopicDetail/11643":
            return httpx.Response(200, text=detail_html)
        if path == "/urp/ican/workflow":
            return httpx.Response(200, text=workflow_list_html)
        if path == "/urp/ican/workflow/new":
            return httpx.Response(200, text=workflow_form_html)
        if path == "/urp/ican/workflow/my":
            return httpx.Response(200, text=workflow_my_html)
        if path == "/ClassSelect.Web.Student/api/ScasStep/CurrentStepIncludeTarget":
            return httpx.Response(
                200,
                json={
                    "SemeYear": 2026,
                    "SemeSter": "20",
                    "StepNo": 3,
                    "StepEnterType": "VLUN",
                    "ScasTitle": "選課",
                    "StepTitle": "正式階段",
                    "IsInClassSelectStep": False,
                    "ScasAnnouncement": "公告",
                    "ScasStepTargetDtos": [],
                },
            )
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_urp_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_FakeTronClass(),  # type: ignore[arg-type]
    )
    status = client.get_student_status()
    assert status["registration"]["count"] == 1
    assert status["transcript"]["downloadable_count"] == 1

    plan = client.get_thesis_plan()
    assert plan["has_plan"] is False
    assert client.list_thesis_categories()["count"] == 2
    search = client.search_thesis_base(subject="服務業管理", limit=5)
    assert search["count"] == 1
    assert search["results"][0]["thesis_id"] == 11643
    detail = client.get_thesis_detail(11643)
    assert detail["title_cn"] == "論文題目"

    graduation = client.get_graduation_documents()
    assert graduation["eligible"] is False
    assert graduation["documents"][0]["document_id"] == "StudScoreGradForStudent"
    with pytest.raises(AppError) as not_eligible:
        client.get_graduation_document_download_link("StudScoreGradForStudent")
    assert not_eligible.value.code == "graduation_not_eligible"

    evaluations = client.get_teaching_evaluations()
    assert evaluations["pending_count"] == 1
    assert evaluations["pending"][0]["plan_id"] == "PLAN1"
    assert evaluations["history_available"] is False
    assert evaluations["expired_issue"] == "http_500"
    assert "ACCESS_TOKEN" not in json.dumps(evaluations, ensure_ascii=False)
    assert "USER_ID" not in json.dumps(evaluations, ensure_ascii=False)

    course_selection = client.get_course_selection_announcement()
    assert course_selection["semester"] == "第二學期"
    assert course_selection["enter_type_label"] == "志願加選"

    templates = client.list_service_application_templates()
    assert templates["count"] == 1
    form = client.get_service_application_template(3859)
    assert form["field_count"] == 1
    assert form["fields"][0]["required"] is True
    mine = client.list_my_service_applications()
    assert mine["count"] == 1
    assert "測試同學" not in json.dumps(mine, ensure_ascii=False)
    assert "S00000001" not in json.dumps(mine, ensure_ascii=False)
