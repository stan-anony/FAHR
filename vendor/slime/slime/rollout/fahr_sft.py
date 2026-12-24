# Modified: non-runtime comments and docstrings removed.
def generate_rollout(args, rollout_id, data_buffer, evaluation=False):
    if evaluation or not args.rollout_global_dataset:
        raise ValueError("FAHR SFT requires a global offline training dataset")
    samples = data_buffer.get_samples(args.rollout_batch_size)
    for group in samples:
        (sample,) = group
        metadata = sample.metadata
        tokens = metadata["input_ids"]
        mask = metadata["loss_mask"]
        if not isinstance(tokens, list) or len(tokens) != len(mask) or not all(x in (0, 1) for x in mask):
            raise ValueError(f"invalid precomputed SFT token mask: {metadata.get('task_id')}")
        if not any(mask[1:]):
            raise ValueError(f"no trainable targets: {metadata.get('task_id')}")
        first = mask.index(1)
        sample.tokens = tokens
        sample.response_length = len(tokens) - first
        sample.loss_mask = mask[first:]
        sample.reward = 0
    return samples
