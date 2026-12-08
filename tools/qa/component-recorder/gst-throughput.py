"""QA-only read-only samples of the installed recorder's GStreamer stages."""

def counters(pipeline, Gst):
    """Identify source, decimator, and recording queue without mutating the pipeline."""
    elements=pipeline.iterate_elements()
    rates=[]
    sources=[]
    queues=[]
    for _ in range(64):
        state,element=elements.next()
        if state==Gst.IteratorResult.DONE:
            break
        if state!=Gst.IteratorResult.OK:
            raise RuntimeError('could not inspect the active recorder pipeline')
        factory=element.get_factory()
        if factory is None:
            continue
        kind=factory.get_name()
        if kind=='videorate':
            rates.append(element)
        elif kind in {'ximagesrc','pipewiresrc'}:
            sources.append(kind)
        elif kind=='queue' and element.get_property('max-size-buffers')==3:
            queues.append(element)
    else:
        raise RuntimeError('too many elements to identify recorder stages')
    if len(rates)!=1 or len(sources)!=1 or len(queues)!=1:
        raise RuntimeError('unexpected installed recorder stages')
    rate=rates[0]
    return {'source':sources[0],
            **{key:int(rate.get_property(key)) for key in ('in','out','drop','duplicate')},
            'record_queue_buffers':int(queues[0].get_property('current-level-buffers'))}


def active_segment(rows):
    """Compare two snapshots only when the decimator counters stayed monotonic."""
    if len(rows)<2:
        return None
    first,last=rows[0],rows[-1]
    interval=last['time']-first['time']
    if interval<1 or first['source']!=last['source']:
        return None
    metrics={key:last[key]-first[key] for key in ('in','out','drop','duplicate')}
    if any(value<0 for value in metrics.values()):
        return None
    return {'seconds':round(interval,2), 'source':first['source'],
            'input_fps':round(metrics['in']/interval,2), 'after_decimator_fps':round(metrics['out']/interval,2),
            'source_frames':metrics['in'], 'decimated_frames':metrics['out'],
            'decimator_drops':metrics['drop'],'decimator_duplicates':metrics['duplicate'],
            'sampled_record_queue_peak':max(row['record_queue_buffers'] for row in rows)}
