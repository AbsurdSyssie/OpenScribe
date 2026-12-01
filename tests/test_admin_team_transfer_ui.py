from datetime import timedelta

from app.celery_app import celery_app
from app.models import CaptureActivityLease, TeamRole, Transcript, utcnow


def _login(client, user):
    return client.post(
        "/login",
        data={"email": user.email, "password": "password-1"},
        follow_redirects=False,
    )


def test_team_transfer_celery_schedule():
    task = "openscribe.process_team_transfers"
    assert celery_app.conf.task_routes[task] == {"queue": "control"}
    schedule = celery_app.conf.beat_schedule["process-team-transfers-every-5-seconds"]
    assert schedule == {"task": task, "schedule": 5.0, "options": {"expires": 5.0}}


def test_admin_team_move_shows_notice_once(client, db_session, make_team, make_user, monkeypatch):
    messages = []
    monkeypatch.setattr("app.services.mail.send_transactional_email", lambda message, **_: messages.append(message))
    source = make_team(name="Source Practice")
    destination = make_team(name="Destination Practice")
    admin = make_user(email="move-admin@example.com", is_system_admin=True)
    member = make_user(email="move-member@example.com", team=source)
    url = f"/admin/users/{member.id}/move"

    _login(client, admin)
    members = client.get(f"/admin?team_id={source.id}&team_tab=members")
    assert f'href="{url}"' in members.text
    dialog = client.get(url)
    assert dialog.status_code == 200
    assert "Describe the approval" not in dialog.text
    assert "Choose a role" in dialog.text

    moved = client.post(
        url,
        data={
            "expected_source_team_id": str(source.id),
            "destination_team_id": str(destination.id),
            "destination_role": "leader",
        },
        follow_redirects=False,
    )
    assert moved.status_code == 303
    result = client.get(moved.headers["location"])
    assert "The clinician moved to Destination Practice." in result.text
    db_session.refresh(member)
    assert member.team_id == destination.id
    assert member.team_role is TeamRole.leader
    assert [message.to_email for message in messages] == [member.email]
    assert "Destination Practice" in messages[0].text_body
    assert "team leader" in messages[0].text_body

    _login(client, member)
    first_workspace = client.get("/workspace")
    assert "Your team has changed" in first_workspace.text
    assert "Source Practice" in first_workspace.text
    assert "Destination Practice" in first_workspace.text
    assert "Your team has changed" not in client.get("/workspace").text


def test_team_move_form_and_attestation_are_system_admin_only(
    client, db_session, make_team, make_user,
):
    source = make_team(name="Approval Source")
    destination = make_team(name="Approval Destination")
    admin = make_user(email="privacy-admin@example.com", is_system_admin=True)
    leader = make_user(email="privacy-leader@example.com", team=source, team_role=TeamRole.leader)
    member = make_user(email="privacy-member@example.com", team=source)
    db_session.add(Transcript(
        owner_user_id=member.id,
        team_id=source.id,
        retention_expires_at=utcnow() + timedelta(days=1),
    ))
    db_session.commit()
    url = f"/admin/users/{member.id}/move"
    form = {
        "expected_source_team_id": str(source.id),
        "destination_team_id": str(destination.id),
        "destination_role": "user",
        "approval_description": "Approved in the practice change record",
    }

    _login(client, leader)
    assert client.get(url).status_code == 403
    assert client.post(url, data={**form, "approved": "true"}).status_code == 403

    _login(client, admin)
    page = client.get(url)
    assert page.status_code == 200
    assert "I have data-controller permission for this move." in page.text
    assert "Leave out patient and consultation information." in page.text
    rejected = client.post(url, data=form, follow_redirects=False)
    assert 400 <= rejected.status_code < 500
    assert form["approval_description"] not in rejected.text
    db_session.refresh(member)
    assert member.team_id == source.id


def test_admin_cannot_force_move_or_delete_capturing_clinician(client, db_session, make_team, make_user):
    source = make_team(name="Recording Source")
    destination = make_team(name="Recording Destination")
    admin = make_user(email="capture-admin@example.com", is_system_admin=True)
    member = make_user(email="capture-member@example.com", team=source)
    root = Transcript(
        owner_user_id=member.id,
        team_id=source.id,
        retention_expires_at=utcnow() + timedelta(days=1),
    )
    db_session.add(root)
    db_session.flush()
    db_session.add(CaptureActivityLease(
        owner_user_id=member.id,
        transcript_id=root.id,
        source="whole_file",
        lease_expires_at=utcnow() + timedelta(seconds=45),
    ))
    db_session.commit()

    _login(client, admin)
    moved = client.post(f"/admin/users/{member.id}/move", data={
        "expected_source_team_id": str(source.id),
        "destination_team_id": str(destination.id),
        "destination_role": "user",
        "force": "true",
    })
    assert moved.status_code == 409
    assert "Stop audio capture" in moved.text
    deleted = client.post(f"/admin/users/{member.id}/delete", data={"return_team_id": str(source.id)})
    assert deleted.status_code == 409
    assert "Stop audio capture" in deleted.text
