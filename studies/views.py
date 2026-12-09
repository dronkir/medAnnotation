import logging
import os

from collections import defaultdict
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseForbidden,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render

from diagnoses.models import (
    Diagnosis,
    ToothDiagnosisMark,
    ToothDiagnosisMarkHistory,
)

from .exports import file_suffix, normalize_text, sanitize_path_part
from .models import Stage, Study, StageStudy, StageStudyFile, StageStudyStatus, FinalToothDiagnosisMark

logger = logging.getLogger(__name__)

# Единственный допустимый формат файла разметки (см. upload_file).
ANNOTATION_FILE_SUFFIX = ".seg.nrrd"

UPPER_TEETH = [18, 17, 16, 15, 14, 13, 12, 11, 21, 22, 23, 24, 25, 26, 27, 28]
LOWER_TEETH = [48, 47, 46, 45, 44, 43, 42, 41, 31, 32, 33, 34, 35, 36, 37, 38]
ALL_TEETH = UPPER_TEETH + LOWER_TEETH


# ─── helpers ──────────────────────────────────────────────────────────────────

def _build_matrix(diagnoses, marks_qs, teeth=ALL_TEETH):
    present = set()
    for m in marks_qs:
        if m.is_present:
            present.add((m.diagnosis_id, m.tooth_number))

    matrix = []
    for d in diagnoses:
        row = {"diagnosis": d, "checked": set()}
        for tooth in teeth:
            if (d.id, tooth) in present:
                row["checked"].add(tooth)
        matrix.append(row)
    return matrix


def _build_final_matrix(diagnoses, stage_study, teeth=ALL_TEETH):
    present = set(
        FinalToothDiagnosisMark.objects
        .filter(stage_study=stage_study, is_present=True)
        .values_list("diagnosis_id", "tooth_number")
    )
    matrix = []
    for d in diagnoses:
        row = {"diagnosis": d, "checked": set()}
        for tooth in teeth:
            if (d.id, tooth) in present:
                row["checked"].add(tooth)
        matrix.append(row)
    return matrix


def _build_discrepancies(diagnoses, experts, marks_by_expert, teeth=ALL_TEETH):
    discrepancies = []
    for d in diagnoses:
        for tooth in teeth:
            votes = []
            for expert in experts:
                is_present = (d.id, tooth) in marks_by_expert[expert.id]
                votes.append({"expert": expert, "is_present": is_present})
            values = [v["is_present"] for v in votes]
            if any(values) and not all(values):
                discrepancies.append({
                    "diagnosis": d,
                    "tooth": tooth,
                    "votes": votes,
                })
    return discrepancies


# ─── stage / study list ───────────────────────────────────────────────────────

@login_required
def stage_list(request):
    stages = Stage.objects.prefetch_related("stage_studies").order_by("order")
    return render(request, "studies/stage_list.html", {"stages": stages})


@login_required
def study_list(request, stage_pk):
    stage = get_object_or_404(Stage, pk=stage_pk)

    if request.user.role == "ANNOTATOR":
        stage_studies = stage.stage_studies.exclude(
            status=StageStudyStatus.APPROVED
        ).select_related("study")
    else:
        stage_studies = stage.stage_studies.all().select_related("study")

    return render(request, "studies/list.html", {
        "stage": stage,
        "stage_studies": stage_studies,
    })


# ─── study workflow ───────────────────────────────────────────────────────────

@login_required
def take_study(request, stage_pk, pk):
    if request.user.role != "ANNOTATOR":
        return HttpResponseForbidden("Только разметчики могут брать задачи в работу.")
    ss = get_object_or_404(StageStudy, pk=pk, stage_id=stage_pk)
    if ss.status == StageStudyStatus.NEW:
        ss.status = StageStudyStatus.IN_PROGRESS
        ss.save(update_fields=["status"])
    return redirect("study_detail", stage_pk=stage_pk, pk=pk)


@login_required
def study_detail(request, stage_pk, pk):
    ss = get_object_or_404(
        StageStudy.objects.select_related("stage", "study").prefetch_related(
            "files__annotator",
            "requirements__tag_group",
        ),
        pk=pk,
        stage_id=stage_pk,
    )
    my_file = None
    if request.user.role == "ANNOTATOR":
        my_file = ss.files.filter(annotator=request.user).first()
    return render(request, "studies/detail.html", {
        "stage_study": ss,
        "my_file": my_file,
    })


@login_required
def upload_file(request, stage_pk, pk):
    if request.user.role != "ANNOTATOR":
        return HttpResponseForbidden("Только разметчики могут загружать файлы.")
    ss = get_object_or_404(StageStudy, pk=pk, stage_id=stage_pk)
    if request.method != "POST":
        return redirect("study_detail", stage_pk=stage_pk, pk=pk)
    uploaded = request.FILES.get("file")
    if not uploaded:
        messages.error(request, "Файл не выбран.")
        return redirect("study_detail", stage_pk=stage_pk, pk=pk)

    # Разметка приходит из 3D Slicer и должна быть только в этом формате:
    # пайплайн читает её через slicerio, любой другой файл он не разберёт.
    if not uploaded.name.lower().endswith(ANNOTATION_FILE_SUFFIX):
        messages.error(
            request,
            f"Нужен файл разметки {ANNOTATION_FILE_SUFFIX}, "
            f"а выбран «{uploaded.name}».")
        return redirect("study_detail", stage_pk=stage_pk, pk=pk)

    study_file, created = StageStudyFile.objects.get_or_create(
        stage_study=ss,
        annotator=request.user,
        defaults={"file": uploaded, "status": StageStudyFile.FileStatus.UPLOADED},
    )
    if not created:
        study_file.file = uploaded
        study_file.status = StageStudyFile.FileStatus.UPLOADED
        study_file.review_comment = ""
        study_file.save(update_fields=["file", "status", "review_comment"])
    return redirect("study_detail", stage_pk=stage_pk, pk=pk)


@login_required
def finish_annotation(request, stage_pk, pk):
    if request.user.role != "ANNOTATOR":
        return HttpResponseForbidden()
    ss = get_object_or_404(StageStudy, pk=pk, stage_id=stage_pk)
    if request.method == "POST" and ss.status == StageStudyStatus.IN_PROGRESS:
        ss.status = StageStudyStatus.UNDER_REVIEW
        ss.save(update_fields=["status"])
    return redirect("study_detail", stage_pk=stage_pk, pk=ss.pk)


# ─── matrix views ─────────────────────────────────────────────────────────────

@login_required
def annotation_matrix(request, stage_pk, pk):
    ss = get_object_or_404(StageStudy, pk=pk, stage_id=stage_pk)
    role = request.user.role
    diagnoses = list(Diagnosis.objects.filter(stage_id=stage_pk))

    # ── EXPERT ───────────────────────────────────────────────────────────────
    if role == "EXPERT":
        marks_qs = ToothDiagnosisMark.objects.filter(
            stage_study=ss,
            expert=request.user,
        )
        matrix = _build_matrix(diagnoses, marks_qs)
        return render(request, "studies/matrix_expert.html", {
            "stage_study": ss,
            "matrix": matrix,
            "upper_teeth": UPPER_TEETH,
            "lower_teeth": LOWER_TEETH,
            "editable": True,
        })

    # ── ADMIN ─────────────────────────────────────────────────────────────────
    if role == "ADMIN":
        all_marks = ToothDiagnosisMark.objects.filter(
            stage_study=ss
        ).select_related("expert")

        expert_ids = list(all_marks.values_list("expert_id", flat=True).distinct())
        from django.contrib.auth import get_user_model
        User = get_user_model()
        experts = list(User.objects.filter(id__in=expert_ids))

        marks_by_expert = defaultdict(set)
        for m in all_marks:
            if m.is_present:
                marks_by_expert[m.expert_id].add((m.diagnosis_id, m.tooth_number))

        expert_matrices = []
        for expert in experts:
            present = marks_by_expert[expert.id]
            matrix = []
            for d in diagnoses:
                row = {"diagnosis": d, "checked": set()}
                for tooth in ALL_TEETH:
                    if (d.id, tooth) in present:
                        row["checked"].add(tooth)
                matrix.append(row)
            expert_matrices.append({"expert": expert, "matrix": matrix})

        discrepancies = _build_discrepancies(diagnoses, experts, marks_by_expert)

        return render(request, "studies/matrix_admin.html", {
            "stage_study": ss,
            "expert_matrices": expert_matrices,
            "discrepancies": discrepancies,
            "upper_teeth": UPPER_TEETH,
            "lower_teeth": LOWER_TEETH,
        })

    # ── ANNOTATOR ─────────────────────────────────────────────────────────────
    if role == "ANNOTATOR":
        matrix = _build_final_matrix(diagnoses, ss)
        return render(request, "studies/matrix_final.html", {
            "stage_study": ss,
            "matrix": matrix,
            "upper_teeth": UPPER_TEETH,
            "lower_teeth": LOWER_TEETH,
            "editable": False,
        })

    return HttpResponseForbidden()


@login_required
def matrix_final(request, stage_pk, pk):
    ss = get_object_or_404(StageStudy, pk=pk, stage_id=stage_pk)
    role = request.user.role
    diagnoses = list(Diagnosis.objects.filter(stage_id=stage_pk))
    matrix = _build_final_matrix(diagnoses, ss)
    editable = role in ("ADMIN", "HEAD_EXPERT")
    return render(request, "studies/matrix_final.html", {
        "stage_study": ss,
        "matrix": matrix,
        "upper_teeth": UPPER_TEETH,
        "lower_teeth": LOWER_TEETH,
        "editable": editable,
    })


# ─── toggle mark ──────────────────────────────────────────────────────────────

@login_required
def toggle_mark(request, stage_pk, pk):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST only"}, status=405)
    if request.user.role != "EXPERT":
        return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)

    ss = get_object_or_404(StageStudy, pk=pk, stage_id=stage_pk)

    diagnosis_id = request.POST.get("diagnosis_id")
    tooth = request.POST.get("tooth")
    value_raw = request.POST.get("value")

    if not all([diagnosis_id, tooth, value_raw is not None]):
        return JsonResponse({"ok": False, "error": "Missing params"}, status=400)

    value = str(value_raw).lower() in ["1", "true", "t", "yes", "on"]

    obj, created = ToothDiagnosisMark.objects.get_or_create(
        stage_study=ss,
        diagnosis_id=diagnosis_id,
        tooth_number=tooth,
        expert=request.user,
        defaults={"is_present": value},
    )

    old_value = obj.is_present
    changed = not created and old_value != value

    if changed:
        obj.is_present = value
        obj.save(update_fields=["is_present"])

    if created or changed:
        ToothDiagnosisMarkHistory.objects.create(
            stage_study=ss,
            diagnosis_id=diagnosis_id,
            tooth_number=tooth,
            expert=request.user,
            is_present=value,
            action=(
                ToothDiagnosisMarkHistory.Action.CREATE
                if created
                else ToothDiagnosisMarkHistory.Action.UPDATE
            ),
        )

    return JsonResponse({"ok": True, "created": created, "changed": changed, "value": value})


@login_required
def toggle_final_mark(request, stage_pk, pk):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST only"}, status=405)
    if request.user.role not in ("ADMIN", "HEAD_EXPERT"):
        return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)

    ss = get_object_or_404(StageStudy, pk=pk, stage_id=stage_pk)

    diagnosis_id = request.POST.get("diagnosis_id")
    tooth = request.POST.get("tooth")
    value_raw = request.POST.get("value")

    if not all([diagnosis_id, tooth, value_raw is not None]):
        return JsonResponse({"ok": False, "error": "Missing params"}, status=400)

    value = str(value_raw).lower() in ["1", "true", "t", "yes", "on"]

    obj, created = FinalToothDiagnosisMark.objects.get_or_create(
        stage_study=ss,
        diagnosis_id=diagnosis_id,
        tooth_number=tooth,
        defaults={"is_present": value, "set_by": request.user},
    )

    if not created and obj.is_present != value:
        obj.is_present = value
        obj.set_by = request.user
        obj.save(update_fields=["is_present", "set_by", "updated_at"])

    return JsonResponse({"ok": True, "value": value})


# ─── history ──────────────────────────────────────────────────────────────────

@login_required
def mark_history(request, stage_pk, pk):
    if request.user.role not in ("EXPERT", "ADMIN", "HEAD_EXPERT"):
        return HttpResponseForbidden()

    ss = get_object_or_404(StageStudy, pk=pk, stage_id=stage_pk)
    history = (
        ToothDiagnosisMarkHistory.objects
        .filter(stage_study=ss)
        .select_related("diagnosis", "expert")
        .order_by("-created_at")
    )
    return render(request, "studies/history.html", {
        "stage_study": ss,
        "history": history,
    })


# ─── защищённая отдача файлов ─────────────────────────────────────────────────

def _download_name(*parts, source_name):
    """Имя файла для браузера: читаемое и разное для разных записей.

    На диске все разметки называются `Segmentation.seg.nrrd` (Django лишь
    дописывает случайный хвост), и при скачивании подряд браузер
    нумерует их сам: `Segmentation.seg (17).nrrd`. Такое имя ломает
    составное расширение и ничего не говорит о пациенте.

    Аргументы:
        parts: Части имени (пациент, разметчик, номер записи).
        source_name: Имя файла в хранилище — из него берётся расширение.

    Возвращает:
        Имя вида `ivanov_ivan_1990_01_01_vladimir_123.seg.nrrd`.
    """
    stem = '_'.join(sanitize_path_part(str(part)) for part in parts if part)
    return f'{stem}{file_suffix(source_name)}'


def _protected_file_response(name, download_name=None):
    """Пустой ответ с `X-Accel-Redirect`: файл с диска отдаёт nginx.

    Django только проверяет права и называет путь. Сам файл уходит через
    `internal`-локацию nginx — снаружи её запросить нельзя, а воркер gunicorn
    не занят на всё время скачивания.

    Аргументы:
        name: Путь файла относительно `MEDIA_ROOT` (`FieldFile.name`).
        download_name: Под каким именем браузер сохранит файл.
            По умолчанию — имя файла на диске.

    Возвращает:
        `HttpResponse` с заголовками для nginx.
    """
    filename = download_name or os.path.basename(name)
    response = HttpResponse()
    # Content-Type пустой — nginx проставит сам по расширению файла.
    response["Content-Type"] = ""
    response["X-Accel-Redirect"] = "/protected-media/" + quote(name)
    response["Content-Disposition"] = (
        f"attachment; filename*=UTF-8''{quote(filename)}")
    return response


@login_required
def download_file(request, pk):
    """Отдаёт файл разметки: свой — разметчику, любой — проверяющему."""
    ssf = get_object_or_404(
        StageStudyFile.objects.select_related("annotator", "stage_study__study"),
        pk=pk)

    is_reviewer = request.user.role in ("EXPERT", "ADMIN", "HEAD_EXPERT")
    if not is_reviewer and ssf.annotator_id != request.user.id:
        return HttpResponseForbidden("Нет доступа к этому файлу.")

    if not ssf.file:
        raise Http404("Файл не прикреплён.")

    return _protected_file_response(ssf.file.name, _download_name(
        normalize_text(ssf.stage_study.study.title),
        ssf.annotator.username,
        ssf.pk,
        source_name=ssf.file.name))


@login_required
def download_source(request, pk):
    """Отдаёт исходный файл снимка — любому авторизованному пользователю."""
    study = get_object_or_404(Study, pk=pk)

    if not study.source_file:
        raise Http404("Исходный файл не загружен.")

    return _protected_file_response(study.source_file.name, _download_name(
        normalize_text(study.title),
        source_name=study.source_file.name))