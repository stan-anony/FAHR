# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("6c2c621")
class L6c2c621(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("file_system", "simple_note")
    difficulty: int = 2
    deprecated: bool = False
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch(
        MIN_NOTES=[15],
        MAX_NOTES=[50],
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


        backup_directory_path = self.rolling_get(
            [
                "~/backups/simple_note/",
                "~/backups/notes/",
                "~/backups/simple_notes/",
                "~/backups/personal_notes/",
            ]
        )

        simple_note_user = models.simple_note.User.find_from(main_user)
        notes = simple_note_user.notes
        if len(notes) < pm.MIN_NOTES.FAIL or len(notes) > pm.MAX_NOTES.FAIL:
            yield Fail(1)
            return


        file_system_access_token = apis.file_system.access_token_from(main_user)
        apis.file_system.delete_directory(
            directory_path=backup_directory_path,
            access_token=file_system_access_token,
            raise_on_failure=False,
        )

        file_path_to_content = {}

        for note in notes:

            file_name = f"{note.title.replace(' ', '_')}.md"

            file_path = f"{backup_directory_path}{file_name}"

            file_content = note.content

            file_path_to_content[file_path] = file_content

        data.public = Munch(backup_directory_path=backup_directory_path)

        data.private = Munch(file_path_to_content=file_path_to_content)

        data.instruction_template = (
            'Export all my Simple Note notes to "{backup_directory_path}" directory in my file system. '
            'The files should be named according to the note title, replacing white space with "_", '
            'and the extension should be ".md".'
        )
        yield Pass()

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        simple_note_access_token = apis.simple_note.access_token_from(main_user)

        notes = find_all_from_pages(
            apis.simple_note.search_notes, access_token=simple_note_access_token
        )

        file_system_access_token = apis.file_system.access_token_from(main_user)

        for note in notes:

            file_name = note.title.replace(" ", "_") + ".md"

            file_path = public_data.backup_directory_path + file_name

            note_content = apis.simple_note.show_note(
                note_id=note.note_id, access_token=simple_note_access_token
            )
            file_content = note_content.content

            apis.file_system.create_file(
                file_path=file_path, content=file_content, access_token=file_system_access_token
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


        changed_model_names = models.changed_model_names()
        test.case(changed_model_names, "==", {"file_system.File", "file_system.Directory"})


        added_files, updated_files, removed_files = models.changed_records("file_system.File")
        test.case(len(updated_files), "==", 0)
        test.case(len(removed_files), "==", 0)

        test.case(
            [file.tilde_path.startswith(public_data.backup_directory_path) for file in added_files],
            "all ==",
            True,
        )

        test.case([file.path.strip().endswith(".md") for file in added_files], "all ==", True)


        added_file_path_to_content = dict_of(added_files, "tilde_path", "content")
        test.case(
            set(added_file_path_to_content.keys()),
            "==",
            set(private_data.file_path_to_content.keys()),
            ignore_case=True,
        )


        test.case(
            set(added_file_path_to_content.values()),
            "==",
            set(private_data.file_path_to_content.values()),
            strip=True,
        )


        test.case(
            added_file_path_to_content,
            "==",
            private_data.file_path_to_content,
            strip=True,
            ignore_case=True,
        )
