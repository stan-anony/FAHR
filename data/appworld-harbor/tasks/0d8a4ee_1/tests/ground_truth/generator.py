# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("0d8a4ee")
class L0d8a4ee(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("phone", "venmo", "splitwise")
    difficulty: int = 2
    deprecated: bool = False
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch()

    def _setup(
        self,
        main_user: MainUser,
        models: ModelCollection,
        apis: ApiCollection,
        create: Creator,
        pm: Munch[str, SearchParameter],
        data: TaskData,
    ) -> Iterator[SetupResult]:


        relation_types = self.rolling_get(
            [
                ["parents", "siblings"],
                ["siblings", "roommates"],
                ["roommates", "friends"],
                ["friends", "siblings"],
            ]
        )

        if is_true(0.5):
            relation_types = shuffled(relation_types)


        app_name = self.rolling_get(["venmo"])

        to_delete_main_users = []

        for relation_type in relation_types:

            relatives = getattr(main_user, relation_type)

            if len(relatives) < 2:
                yield Fail(1)
                return


            num_to_delete = choose_from_range(1, len(relatives) // 2)

            to_delete_main_users += sample_from_list(num_to_delete, relatives)

        no_account_phone_user_ids = []


        for to_delete_main_user in to_delete_main_users:
            app_user = getattr(models, app_name).User.find_from(to_delete_main_user)
            access_token = getattr(apis, app_name).access_token_from(app_user)
            getattr(apis, app_name).delete_account(access_token=access_token)

            no_account_phone_user_ids.append(models.phone.User.find_from(to_delete_main_user).id)


        message_text = self.rolling_get(
            [
                f"Please get on {app_name}.",
                f"Get on {app_name} please!",
                f"Make an account on {app_name} please.",
            ]
        )

        data.private.no_account_phone_user_ids = no_account_phone_user_ids

        data.public = Munch(
            message_text=message_text, app_name=app_name, relation_types=relation_types
        )

        data.instruction_template = (
            "Send the following phone message to my {{natural_join(relation_types)}}, "
            'who do not have a {app_name} account, "{message_text}".'
        )

        self._set_required_apps(["phone", app_name])
        yield Pass()

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        phone_access_token = apis.phone.access_token_from(main_user)


        people_contacts = []
        for relation in public_data.relation_types:
            people_contacts += find_all_from_pages(
                apis.phone.search_contacts,
                access_token=phone_access_token,
                query=relation,
                relationship=relation,
            )

        for person_contact in people_contacts:

            if public_data.app_name == "venmo":

                venmo_access_token = apis.venmo.access_token_from(main_user)

                profile = apis.venmo.show_profile(
                    email=person_contact.email,
                    access_token=venmo_access_token,
                    raise_on_failure=False,
                )

            if public_data.app_name == "splitwise":

                profile = apis.splitwise.show_profile(
                    email=person_contact.email,
                    raise_on_failure=False,
                )


            if "message" in profile and profile.message == "Account for this email does not exist.":


                apis.phone.send_text_message(
                    phone_number=person_contact.phone_number,
                    message=public_data.message_text,
                    access_token=phone_access_token,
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
        test.case(
            changed_model_names,
            "==",
            {"phone.GlobalTextMessage", "phone.UserTextMessage"},
        )

        _, _, removed_user_text_messages = models.changed_records("phone.UserTextMessage")
        test.case(len(removed_user_text_messages), "==", 0)


        added_global_text_messages, _, _ = models.changed_records("phone.GlobalTextMessage")
        added_receiver_ids = list_of(added_global_text_messages, "receiver_id")
        test.case(
            added_receiver_ids, "==", private_data.no_account_phone_user_ids, ignore_order=True
        )

        added_messages = list_of(added_global_text_messages, "message")
        test.case(added_messages, "all ==", public_data.message_text, normalize_text=True)
