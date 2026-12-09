from collections import defaultdict

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from studies.models import Stage, StageStudy, StageStudyFile
from users.models import User


@login_required
def stage_dashboard(request):
    stages = list(Stage.objects.order_by("order"))

    annotators = list(User.objects.filter(role="ANNOTATOR").order_by("username"))
    experts = list(User.objects.filter(role="EXPERT").order_by("username"))

    stage_studies = list(
        StageStudy.objects
        .select_related("stage", "study")
        .filter(stage__in=stages)
        .order_by("stage__order", "study__title")
    )

    stage_study_ids = [ss.id for ss in stage_studies]

    files = StageStudyFile.objects.filter(
        stage_study_id__in=stage_study_ids
    ).select_related("annotator")

    # индекс: (stage_study_id, user_id) -> file
    file_index = {
        (f.stage_study_id, f.annotator_id): f
        for f in files
    }

    grouped = defaultdict(list)
    for ss in stage_studies:
        grouped[ss.stage_id].append(ss)

    data = []

    for stage in stages:
        rows = []

        for ss in grouped.get(stage.id, []):
            ssid = ss.id

            # Колонки разметчиков
            annotator_cols = []
            annotators_done = 0

            for u in annotators:
                f = file_index.get((ssid, u.id))
                done = f is not None

                annotator_cols.append({
                    "user": u,
                    "file": f,
                    "done": done,
                    "status": f.status if f else None,
                })

                if done:
                    annotators_done += 1

            # Колонки экспертов
            expert_cols = []
            experts_accepted = 0

            for u in experts:
                f = file_index.get((ssid, u.id))
                accepted = f is not None and f.status == "ACCEPTED"

                expert_cols.append({
                    "user": u,
                    "file": f,
                    "done": accepted,
                    "status": f.status if f else None,
                })

                if accepted:
                    experts_accepted += 1

            all_annotators_done = annotators_done == len(annotators) and bool(annotators)
            all_experts_accepted = experts_accepted == len(experts) and bool(experts)

            if all_experts_accepted:
                status = "APPROVED"
            elif all_annotators_done:
                status = "UNDER_REVIEW"
            elif annotators_done > 0:
                status = "IN_PROGRESS"
            else:
                status = "NEW"

            rows.append({
                "stage_study": ss,
                "annotators": annotator_cols,
                "experts": expert_cols,
                "status": status,
            })

        data.append({
            "stage": stage,
            "rows": rows,
            "annotators": annotators,
            "experts": experts,
        })

    return render(request, "dashboard/stage_dashboard.html", {"data": data})