// Scale list endpoints trim detail fields by default. Callers that render
// full records request the trimmed fields explicitly with `fields`.
export const REVIEW_LIST_FIELDS =
  "id,camera,start_time,end_time,severity,thumb_path,data,has_been_reviewed";

export const EVENT_LIST_FIELDS =
  "id,camera,label,zones,start_time,end_time,has_clip,has_snapshot,plus_id,sub_label,top_score,false_positive,box,data";

export const RECORDING_LIST_FIELDS =
  "id,start_time,end_time,segment_size,motion,objects,motion_heatmap,duration";
