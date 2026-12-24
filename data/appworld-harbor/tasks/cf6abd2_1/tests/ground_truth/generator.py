# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("cf6abd2")
class Lcf6abd2(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("simple_note",)
    difficulty: int = 1
    deprecated: bool = False
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch(
        MIN_BUCKET_LIST_ACTIVITIES=[10, 9, 8, 7, 6, 5, 4],
        MIN_DONE_BUCKET_LIST_ACTIVITIES=[2],
        MIN_NOT_DONE_BUCKET_LIST_ACTIVITIES=[2],
    )

    def _setup(
        self,
        main_user: MainUser,
        models: ModelCollection,
        apis: ApiCollection,
        create: Creator,
        pm: Munch[str, SearchParameter],
        data: TaskData,
    ) -> Iterator[SetupResult]:


        done_or_not = self.rolling_get(["done", "not done"])

        simple_note_user = models.simple_note.User.find_from(main_user)

        note = models.simple_note.Note.find_one(
            user_id=simple_note_user.id, title="My Bucket List ([x] = done, [ ] = not done))"
        )

        if not note:
            yield Fail(1)
            return

        if len(note.data) < pm.MIN_BUCKET_LIST_ACTIVITIES.FAIL:
            yield Fail(2)

        done_activity_data = [item for item in note.data if item["done"]]
        if len(done_activity_data) < pm.MIN_DONE_BUCKET_LIST_ACTIVITIES.FAIL:
            yield Fail(3)

        not_done_activity_data = [item for item in note.data if not item["done"]]
        if len(not_done_activity_data) < pm.MIN_NOT_DONE_BUCKET_LIST_ACTIVITIES.FAIL:
            yield Fail(4)

        note_id = note.id

        note_content = note.content

        if done_or_not == "done":
            candidate_activity_data = not_done_activity_data
        else:
            candidate_activity_data = done_activity_data
        candidate_activities = list_of(candidate_activity_data, "activity")

        for activity in shuffled(candidate_activities):

            if activity in self.used.activities:
                continue

            if done_or_not == "done":

                assert note_content.count(f"[ ] {activity}") == 1
                note_content = note_content.replace(f"[ ] {activity}", f"[x] {activity}")

            else:

                assert note_content.count(f"[x] {activity}") == 1
                note_content = note_content.replace(f"[x] {activity}", f"[ ] {activity}")

            note_header_line = note_content.strip().split("\n")[0]

            note_body_lines = note_content.strip().split("\n")[1:]

            data.public = Munch(
                bucket_list_activity=activity,
                done_or_not=done_or_not,
            )

            data.private = Munch(
                note_id=note_id,
                note_header_line=note_header_line,
                note_body_lines=note_body_lines,
            )

            data.instruction_template = (
                'Mark "{bucket_list_activity}" in my Bucket List Simple Note as {done_or_not}.'
            )

            self.used.activities.append(activity)
            yield Pass()
            return
        yield Fail(5)

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        simple_note_access_token = apis.simple_note.access_token_from(main_user)

        bucket_list_note = find_one_from_pages(
            apis.simple_note.search_notes,
            access_token=simple_note_access_token,
            query="bucket list",
        )

        note_content = apis.simple_note.show_note(
            note_id=bucket_list_note.note_id, access_token=simple_note_access_token
        ).content

        if public_data.done_or_not == "done":

            updated_note_content = note_content.replace(
                f"[ ] {public_data.bucket_list_activity}", f"[x] {public_data.bucket_list_activity}"
            )

        if public_data.done_or_not == "not done":

            updated_note_content = note_content.replace(
                f"[x] {public_data.bucket_list_activity}", f"[ ] {public_data.bucket_list_activity}"
            )

        apis.simple_note.update_note(
            note_id=bucket_list_note.note_id,
            content=updated_note_content,
            access_token=simple_note_access_token,
        )
        return None

    def evaluation(
        self,
        test: TestTracker,
        public_data: Munch,
        private_data: Munch,
        main_user: MainUser,
        models: ModelCollectionPair,
        ground_truth_answer: AnswerType,
        predicted_answer: AnswerType,
    ) -> None:


        test.case(models.changed_model_names(), "==", {"simple_note.Note"})


        added_notes, updated_notes, removed_notes = models.changed_records("simple_note.Note")
        test.case(len(added_notes), "==", 0)
        test.case(len(removed_notes), "==", 0)

        test.case(len(updated_notes), "==", 1)
        updated_note = updated_notes[0]

        test.case(updated_note.id, "==", private_data.note_id)

        header_line = updated_note.content.strip().split("\n")[0]
        test.case(header_line, "==", private_data.note_header_line)


        body_lines = updated_note.content.strip().split("\n")[1:]
        test.case(body_lines, "==", private_data.note_body_lines, normalize_text=True)


        changed_field_names = models.changed_field_names("simple_note.Note", updated_note.id)
        test.case(changed_field_names, "all not in", ["title", "tags", "pinned"])
